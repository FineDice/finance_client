"""Offline tests: MT5Client must not execute an order twice when it resends after a timeout.

A TRADE_RETCODE_TIMEOUT/CONNECTION/REJECT reply was resent up to 3 times without looking at the
account, so an order the broker had executed despite the timeout reply was executed again. Now a
request that adds exposure (open/pending/close) is resent only after a reply that proves it was not
executed (REJECT). After a reply that leaves execution unknown (timeout, connection error, ...) it is
never resent: the account is checked, and the result is success if the execution is found, otherwise
an OrderStateUnknown failure (not finding it is no proof). MetaTrader5 is a stub/fake: nothing reaches
a terminal.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt5_stub import FakeBroker, install  # noqa: E402

install()  # before finance_client.mt5 is imported

module_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
sys.path.insert(0, module_path)

from finance_client import db  # noqa: E402
from finance_client.enum import OrderStateUnknown  # noqa: E402
from finance_client.mt5.client import MT5Client  # noqa: E402

SYMBOL = "USDJPY"


def _bare_client(user_name="USDJPY_swing", magic=None):
    client = object.__new__(MT5Client)
    client.user_name = user_name
    client.magic = magic
    client.back_test = False
    client.leverage = 25
    client._open_orders = {}
    client._MT5Client__ignore_order = False
    return client


class _GuardCase(unittest.TestCase):
    def setUp(self):
        # no real waiting between the checks/resends
        p = patch("finance_client.mt5.client.sleep")
        self.sleep = p.start()
        self.addCleanup(p.stop)

    def use(self, broker):
        p = patch("finance_client.mt5.client.mt5", broker)
        p.start()
        self.addCleanup(p.stop)
        return broker


# Each order kind: (label, call(client) -> (suc, detail))
ORDER_KINDS = [
    ("market_buy", lambda c: c._market_buy(SYMBOL, 150.0, 0.1)),
    ("market_sell", lambda c: c._market_sell(SYMBOL, 150.0, 0.1)),
    ("buy_limit", lambda c: c._buy_limit(SYMBOL, 149.5, 0.1, order_number=123456789)),
    ("sell_limit", lambda c: c._sell_limit(SYMBOL, 150.5, 0.1, order_number=123456789)),
    ("buy_stop", lambda c: c._buy_stop(SYMBOL, 150.5, 0.1, None, None, order_number=123456789)),
    ("sell_stop", lambda c: c._sell_stop(SYMBOL, 149.5, 0.1, None, None, order_number=123456789)),
]


class TestOpenOrderResendGuard(_GuardCase):
    """The three acceptance cases, for market and pending (limit/stop) orders."""

    def test_timeout_but_executed_sends_once(self):
        for label, call in ORDER_KINDS:
            with self.subTest(label):
                broker = self.use(FakeBroker(["timeout_executed"]))
                suc, ticket = call(_bare_client())
                self.assertTrue(suc)
                self.assertEqual(len(broker.sent), 1, "must not resend an order that was executed")
                self.assertEqual(len(broker.executed), 1)
                self.assertEqual(ticket, broker.next_ticket)

    def test_timeout_not_found_is_not_resent_and_reports_unknown(self):
        # code review blocking item: "not found in the checks" is no proof of "not executed"
        for outcome in ("timeout", "connection"):
            for label, call in ORDER_KINDS:
                with self.subTest(f"{label}/{outcome}"):
                    broker = self.use(FakeBroker([outcome, "done"]))
                    suc, detail = call(_bare_client())
                    self.assertFalse(suc)
                    self.assertIsInstance(detail, OrderStateUnknown)
                    self.assertEqual(len(broker.sent), 1, "must not resend after a reply that leaves execution unknown")
                    self.assertEqual(len(broker.executed), 0)

    def test_cannot_tell_does_not_resend_and_reports_unknown(self):
        for outcome in ("timeout_executed", "timeout"):
            for label, call in ORDER_KINDS:
                with self.subTest(f"{label}/{outcome}"):
                    broker = self.use(FakeBroker([outcome, "done"]))
                    broker.fail_queries_after_next_send()
                    suc, detail = call(_bare_client())
                    self.assertFalse(suc)
                    self.assertIsInstance(detail, OrderStateUnknown)
                    self.assertIsInstance(detail, str)  # existing callers treat it as an error message
                    self.assertEqual(len(broker.sent), 1, "must not resend when the state is unknown")


class TestOpenOrderResendGuardDetails(_GuardCase):

    def test_connection_error_but_executed_is_found(self):
        broker = self.use(FakeBroker([(10031, True), "done"]))  # CONNECTION reply, executed anyway
        suc, ticket = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 1)
        self.assertEqual(ticket, broker.next_ticket)

    def test_execution_seen_only_on_second_look_is_not_resent(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        broker.appear_late = True
        suc, ticket = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 1)
        self.assertEqual(ticket, broker.next_ticket)

    def test_query_failing_before_send_still_sends_but_does_not_resend(self):
        broker = self.use(FakeBroker(["timeout", "done"]))
        broker.fail_queries = True
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)

    def test_success_path_is_one_send(self):
        broker = self.use(FakeBroker(["done"]))
        suc, ticket = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 1)
        self.assertEqual(ticket, broker.next_ticket)

    def test_gives_up_after_three_resends_when_always_rejected(self):
        broker = self.use(FakeBroker(["reject"] * 5))
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertNotIsInstance(detail, OrderStateUnknown)  # known: nothing was executed
        self.assertEqual(len(broker.sent), 4)
        self.assertEqual(len(broker.executed), 0)

    def test_repeated_timeouts_are_sent_once(self):
        broker = self.use(FakeBroker(["timeout"] * 5))
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)

    def test_unrelated_new_order_on_symbol_makes_state_unknown(self):
        broker = self.use(FakeBroker(["timeout", "done"]))
        client = _bare_client()
        original_send = broker.order_send

        def send_and_someone_else_trades(request):
            reply = original_send(request)
            broker.history.append(broker.make_order(9999, broker.ORDER_TYPE_SELL, 0.3, comment="", state=broker.ORDER_STATE_FILLED))
            return reply

        broker.order_send = send_and_someone_else_trades
        suc, detail = client._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)

    def test_two_matching_new_orders_make_state_unknown(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        original_send = broker.order_send

        def send_twice_executed(request):
            reply = original_send(request)
            broker._execute(request)  # the same request shows up twice
            return reply

        broker.order_send = send_twice_executed
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)

    def test_rejected_matching_order_is_not_taken_for_the_execution(self):
        broker = self.use(FakeBroker(["timeout", "done"]))
        original_send = broker.order_send

        def send_rejected(request):
            reply = original_send(request)
            if len(broker.sent) == 1:
                broker.history.append(
                    broker.make_order(
                        7777,
                        request["type"],
                        request["volume"],
                        magic=request["magic"],
                        comment=request["comment"],
                        state=broker.ORDER_STATE_REJECTED,
                    )
                )
            return reply

        broker.order_send = send_rejected
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        # a dead matching order is not "executed"; nothing else found -> unknown, still no resend
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)

    def test_existing_orders_are_not_mistaken_for_the_new_one(self):
        for outcome in ("timeout", "timeout_executed"):
            with self.subTest(outcome):
                broker = self.use(FakeBroker([outcome, "done"]))
                # an identical earlier order of this client is already in the history
                broker.history.append(broker.make_order(4000, broker.ORDER_TYPE_BUY, 0.1, comment="USDJPY_swing", state=broker.ORDER_STATE_FILLED))
                suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
                self.assertEqual(len(broker.sent), 1)
                self.assertNotEqual(detail, 4000)
                if outcome == "timeout":
                    self.assertFalse(suc)
                    self.assertIsInstance(detail, OrderStateUnknown)
                else:
                    self.assertTrue(suc)
                    self.assertEqual(detail, broker.next_ticket)


class TestCloseResendGuard(_GuardCase):

    def _client_with_position(self, broker, volume=0.3):
        broker.add_position(4242, broker.POSITION_TYPE_BUY, volume, comment="USDJPY_swing")
        return _bare_client()

    def test_close_timeout_but_executed_is_not_resent(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        client = self._client_with_position(broker)
        result = client._sell_to_close(SYMBOL, 150.0, 0.1, result=4242)
        self.assertTrue(result)
        self.assertEqual(len(broker.sent), 1)
        self.assertAlmostEqual(broker.positions[4242].volume, 0.2)

    def test_close_timeout_not_found_is_not_resent_and_reports_unknown(self):
        for outcome in ("timeout", "connection"):
            with self.subTest(outcome):
                broker = self.use(FakeBroker([outcome, "done"]))
                client = self._client_with_position(broker)
                result = client._buy_to_close(SYMBOL, 150.0, 0.1, result=4242)
                self.assertIsInstance(result, OrderStateUnknown)
                self.assertEqual(len(broker.sent), 1)
                self.assertAlmostEqual(broker.positions[4242].volume, 0.3)

    def test_close_state_unknown_is_not_resent_and_is_reported(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        broker.fail_queries_after_next_send()
        client = self._client_with_position(broker)
        result = client._sell_to_close(SYMBOL, 150.0, 0.1, result=4242)
        self.assertIsInstance(result, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)


class TestIdempotentRequestsStillRetry(_GuardCase):
    """modify/remove/SL-TP add no exposure when repeated: resent as before, without account checks."""

    def test_cancel_order_retries(self):
        broker = self.use(FakeBroker(["timeout", "done"]))
        client = _bare_client()
        with patch("finance_client.client_base.ClientBase.cancel_order", return_value=True):
            self.assertTrue(client.cancel_order(5001))
        self.assertEqual(len(broker.sent), 2)


class TestOpenTradeReportsUnknown(_GuardCase):
    """Through the public API: open_trade()/close_position() hand OrderStateUnknown to the caller."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(self.tmp.name)  # anything the client writes by default lands in the temp dir
        self.addCleanup(os.chdir, cwd)

    def _client(self, broker):
        broker.initialize = lambda *a, **k: True
        broker.account_info = lambda: type("A", (), {"login": 1, "server": "Fake-Demo", "leverage": 25})()
        storage = db.PositionSQLiteStorage(os.path.join(self.tmp.name, "positions.db"), "Fake-Demo", "USDJPY_swing")
        client = MT5Client(1, "unused", "Fake-Demo", simulation=False, user_name="USDJPY_swing", storage=storage)
        self.addCleanup(lambda: getattr(storage, "close", lambda: None)())
        return client

    def test_open_trade_returns_unknown(self):
        broker = self.use(FakeBroker(["timeout", "done"]))
        broker.fail_queries_after_next_send()
        client = self._client(broker)
        suc, detail = client.open_trade(True, SYMBOL, volume=0.1, price=150.0)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)

    def test_open_trade_timeout_but_executed_returns_the_position(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        client = self._client(broker)
        suc, position = client.open_trade(True, SYMBOL, volume=0.1, price=150.0)
        self.assertTrue(suc)
        self.assertEqual(position.result, broker.next_ticket)
        self.assertEqual(len(broker.sent), 1)

    def test_close_position_reports_unknown(self):
        broker = self.use(FakeBroker(["done", "timeout_executed", "done"]))
        client = self._client(broker)
        suc, position = client.open_trade(True, SYMBOL, volume=0.1, price=150.0)
        self.assertTrue(suc)
        broker.fail_queries_after_next_send()
        closed = client.close_position(position=position, price=150.1)
        self.assertTrue(closed.error)
        self.assertIsInstance(closed.msg, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 2)


class TestOwnCloseIsNotTakenForTheNewOrder(_GuardCase):
    """QA required fix 1: an order closing an existing position is not "the new order executed"."""

    def _send_then(self, broker, side_effect):
        original_send = broker.order_send

        def send(request):
            reply = original_send(request)
            if len(broker.sent) == 1:
                side_effect(request)
            return reply

        broker.order_send = send

    def test_own_close_during_timeout_is_not_executed(self):
        # market buy times out (not executed); meanwhile the same agent closes its 0.1 short:
        # the close is a BUY with the same comment/magic/volume, but points at the short position
        for outcome in ("timeout", "connection"):
            with self.subTest(outcome):
                broker = self.use(FakeBroker([outcome, "done"]))
                short = broker.add_position(4300, broker.POSITION_TYPE_SELL, 0.1, comment="USDJPY_swing")
                self._send_then(
                    broker,
                    lambda request: broker._execute(
                        {
                            "action": broker.TRADE_ACTION_DEAL,
                            "symbol": SYMBOL,
                            "type": broker.ORDER_TYPE_BUY,
                            "volume": 0.1,
                            "magic": 0,
                            "comment": "USDJPY_swing",
                            "position": short.ticket,
                        }
                    ),
                )
                suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
                self.assertFalse(suc, "the close of the short must not be reported as the new buy")
                self.assertIsInstance(detail, OrderStateUnknown)
                self.assertEqual(len(broker.sent), 1)
                opened = [r for r in broker.executed if r.get("position") is None]
                self.assertEqual(opened, [], "no new buy was executed")

    def test_own_open_is_still_found_when_a_close_happened_too(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        short = broker.add_position(4300, broker.POSITION_TYPE_SELL, 0.1, comment="USDJPY_swing")
        self._send_then(
            broker,
            lambda request: broker._execute(
                {
                    "action": broker.TRADE_ACTION_DEAL,
                    "symbol": SYMBOL,
                    "type": broker.ORDER_TYPE_BUY,
                    "volume": 0.1,
                    "magic": 0,
                    "comment": "USDJPY_swing",
                    "position": short.ticket,
                }
            ),
        )
        suc, ticket = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 1)
        self.assertEqual(ticket, 5001)  # the opening order, not the close (5002)

    def test_manual_trade_is_not_taken_for_an_account_wide_request(self):
        # QA suggestion 3: user_name None and no magic -> the request looks exactly like a manual trade
        broker = self.use(FakeBroker(["timeout", "done"]))
        self._send_then(
            broker,
            lambda request: broker.history.append(
                broker.make_order(
                    9100, broker.ORDER_TYPE_BUY, 0.1, comment="", magic=0, state=broker.ORDER_STATE_FILLED, reason=broker.ORDER_REASON_CLIENT
                )
            ),
        )
        suc, detail = _bare_client(user_name=None)._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)

    def test_account_wide_request_is_still_found(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        suc, ticket = _bare_client(user_name=None)._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 1)
        self.assertEqual(ticket, broker.next_ticket)


CLOSE_KINDS = [
    ("sell_to_close", lambda c: c._sell_to_close(SYMBOL, 150.0, 0.1, result=4242)),
    ("buy_to_close", lambda c: c._buy_to_close(SYMBOL, 150.0, 0.1, result=4242)),
]


class TestDisconnectedTerminalIsUnknown(_GuardCase):
    """QA required fix 2: a terminal that is not connected can't tell "not executed"; no resend."""

    def test_open_and_pending_orders(self):
        for outcome in ("timeout", "timeout_executed", "connection"):
            for label, call in ORDER_KINDS:
                with self.subTest(f"{label}/{outcome}"):
                    broker = self.use(FakeBroker([outcome, "done"]))
                    broker.disconnect_after_next_send()
                    suc, detail = call(_bare_client())
                    self.assertFalse(suc)
                    self.assertIsInstance(detail, OrderStateUnknown)
                    self.assertEqual(len(broker.sent), 1, "must not resend while disconnected")

    def test_close_orders(self):
        for outcome in ("timeout", "timeout_executed", "connection"):
            for label, call in CLOSE_KINDS:
                with self.subTest(f"{label}/{outcome}"):
                    broker = self.use(FakeBroker([outcome, "done"]))
                    broker.add_position(4242, broker.POSITION_TYPE_BUY, 0.3, comment="USDJPY_swing")
                    broker.disconnect_after_next_send()
                    self.assertIsInstance(call(_bare_client()), OrderStateUnknown)
                    self.assertEqual(len(broker.sent), 1)

    def test_disconnected_before_sending_sends_once_then_unknown(self):
        broker = self.use(FakeBroker(["connection", "done"]))
        broker.connected = False
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)

    def test_terminal_info_failing_is_unknown(self):
        for label, terminal_info in (("None", lambda: None), ("raises", lambda: 1 / 0), ("no attribute", lambda: object())):
            with self.subTest(label):
                broker = self.use(FakeBroker(["timeout", "done"]))
                original_send = broker.order_send

                def send(request, broker=broker, original_send=original_send, terminal_info=terminal_info):
                    reply = original_send(request)
                    broker.terminal_info = terminal_info
                    return reply

                broker.order_send = send
                suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
                self.assertFalse(suc)
                self.assertIsInstance(detail, OrderStateUnknown)
                self.assertEqual(len(broker.sent), 1)

    def test_connected_terminal_still_finds_the_execution(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        suc, ticket = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 1)
        self.assertEqual(ticket, broker.next_ticket)


class TestOrderSendNoneIsUnknown(_GuardCase):
    """PM item 3: order_send() returning None -> OrderStateUnknown for open/pending/close; still no resend."""

    def test_open_and_pending_orders(self):
        for outcome in ("none", "none_executed"):
            for label, call in ORDER_KINDS:
                with self.subTest(f"{label}/{outcome}"):
                    broker = self.use(FakeBroker([outcome, "done"]))
                    suc, detail = call(_bare_client())
                    self.assertFalse(suc)
                    self.assertIsInstance(detail, OrderStateUnknown)
                    self.assertEqual(len(broker.sent), 1)

    def test_close_orders(self):
        for label, call in CLOSE_KINDS:
            with self.subTest(label):
                broker = self.use(FakeBroker(["none_executed", "done"]))
                broker.add_position(4242, broker.POSITION_TYPE_BUY, 0.3, comment="USDJPY_swing")
                self.assertIsInstance(call(_bare_client()), OrderStateUnknown)
                self.assertEqual(len(broker.sent), 1)

    def test_cancel_is_unchanged(self):
        # modify/remove/SL-TP: a None reply stays a plain failure, without resend (as before)
        broker = self.use(FakeBroker(["none", "done"]))
        with patch("finance_client.client_base.ClientBase.cancel_order", return_value=True):
            self.assertFalse(_bare_client().cancel_order(5001))
        self.assertEqual(len(broker.sent), 1)


class TestPendingOrderMagicWithoutOrderNumber(_GuardCase):
    """PM item 4: _buy_limit/_buy_stop/_sell_stop without order_number send magic None, as on master."""

    CALLS = [
        ("buy_limit", lambda c: c._buy_limit(SYMBOL, 149.5, 0.1)),
        ("buy_stop", lambda c: c._buy_stop(SYMBOL, 150.5, 0.1, None, None)),
        ("sell_stop", lambda c: c._sell_stop(SYMBOL, 149.5, 0.1, None, None)),
    ]

    def test_magic_is_none_without_client_magic(self):
        for label, call in self.CALLS:
            with self.subTest(label):
                broker = self.use(FakeBroker(["done"]))
                suc, _ = call(_bare_client())
                self.assertTrue(suc)
                self.assertIn("magic", broker.sent[0])
                self.assertIsNone(broker.sent[0]["magic"])

    def test_client_magic_is_used_when_set(self):
        for label, call in self.CALLS:
            with self.subTest(label):
                broker = self.use(FakeBroker(["done"]))
                call(_bare_client(magic=424242))
                self.assertEqual(broker.sent[0]["magic"], 424242)

    def test_guard_finds_an_order_sent_with_magic_none(self):
        # MT5 stores magic None as 0; the guard must still recognise the order as this request
        for label, call in self.CALLS:
            with self.subTest(label):
                broker = self.use(FakeBroker(["timeout_executed", "done"]))
                suc, ticket = call(_bare_client())
                self.assertTrue(suc)
                self.assertEqual(len(broker.sent), 1)
                self.assertEqual(ticket, broker.next_ticket)


class TestResendCheckSettings(_GuardCase):
    """PM item 5: the wait before each check and the number of checks are client settings."""

    def test_defaults_are_unchanged(self):
        self.assertEqual(MT5Client._RESEND_RECHECK_WAIT, 1.0)
        self.assertEqual(MT5Client._RESEND_RECHECK_COUNT, 2)
        self.use(FakeBroker(["timeout", "done"]))
        _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertEqual([c.args for c in self.sleep.call_args_list], [(1.0,), (1.0,)])

    def test_late_execution_beyond_the_checks_is_not_resent(self):
        # was the remaining risk (visible only on the 3rd look -> resent -> executed twice); now unknown, once
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        broker.appear_on_look = 3
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 1)
        self.assertEqual(len(broker.executed), 1)

    def test_more_checks_catch_a_late_execution(self):
        broker = self.use(FakeBroker(["timeout_executed", "done"]))
        broker.appear_on_look = 3
        client = _bare_client()
        client._RESEND_RECHECK_COUNT = 3
        client._RESEND_RECHECK_WAIT = 2.5
        suc, ticket = client._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 1)
        self.assertEqual(ticket, broker.next_ticket)
        self.assertEqual([c.args for c in self.sleep.call_args_list], [(2.5,)] * 3)

    def test_close_uses_the_settings_too(self):
        broker = self.use(FakeBroker(["timeout", "done"]))
        broker.add_position(4242, broker.POSITION_TYPE_BUY, 0.3, comment="USDJPY_swing")
        client = _bare_client()
        client._RESEND_RECHECK_COUNT = 4
        client._RESEND_RECHECK_WAIT = 0.5
        # all 4 checks are used; nothing found -> unknown, not resent
        self.assertIsInstance(client._sell_to_close(SYMBOL, 150.0, 0.1, result=4242), OrderStateUnknown)
        self.assertEqual([c.args for c in self.sleep.call_args_list], [(0.5,)] * 4)
        self.assertEqual(len(broker.sent), 1)

    def test_constructor_takes_and_validates_the_settings(self):
        broker = self.use(FakeBroker([]))
        broker.initialize = lambda *a, **k: True
        broker.account_info = lambda: type("A", (), {"login": 1, "server": "Fake-Demo", "leverage": 25})()
        with patch("finance_client.client_base.ClientBase.__init__", return_value=None):
            c = MT5Client(1, "unused", "Fake-Demo", simulation=True, resend_check_wait=3, resend_check_count=5)
            self.assertEqual((c._RESEND_RECHECK_WAIT, c._RESEND_RECHECK_COUNT), (3.0, 5))
            d = MT5Client(1, "unused", "Fake-Demo", simulation=True)
            self.assertEqual((d._RESEND_RECHECK_WAIT, d._RESEND_RECHECK_COUNT), (1.0, 2))
            self.assertEqual(MT5Client._RESEND_RECHECK_WAIT, 1.0)  # the class default is not changed
            for kwargs in (
                {"resend_check_wait": -1},
                {"resend_check_wait": "1"},
                {"resend_check_wait": float("nan")},
                {"resend_check_count": 0},
                {"resend_check_count": 1.5},
                {"resend_check_count": True},
            ):
                with self.subTest(kwargs), self.assertRaises(ValueError):
                    MT5Client(1, "unused", "Fake-Demo", simulation=True, **kwargs)


CLOSE_CASES = [
    # (label, position volume, close call): full and partial closes of position 4242
    ("full_sell_to_close", 0.1, lambda c: c._sell_to_close(SYMBOL, 150.0, 0.1, result=4242)),
    ("full_buy_to_close", 0.1, lambda c: c._buy_to_close(SYMBOL, 150.0, 0.1, result=4242)),
    ("partial_sell_to_close", 0.3, lambda c: c._sell_to_close(SYMBOL, 150.0, 0.1, result=4242)),
    ("partial_buy_to_close", 0.3, lambda c: c._buy_to_close(SYMBOL, 150.0, 0.1, result=4242)),
]


class TestLateExecutionIsNeverResent(_GuardCase):
    """Code review blocking item: an execution that shows up after the checks must not lead to a resend."""

    LATE_LOOKS = (3, 5)  # with the default 2 checks, visible only after the checks are used up

    def test_open_and_pending_orders(self):
        for look in self.LATE_LOOKS:
            for label, call in ORDER_KINDS:
                with self.subTest(f"{label}/look{look}"):
                    broker = self.use(FakeBroker(["timeout_executed", "done"]))
                    broker.appear_on_look = look
                    suc, detail = call(_bare_client())
                    self.assertFalse(suc)
                    self.assertIsInstance(detail, OrderStateUnknown)
                    self.assertEqual(len(broker.sent), 1)
                    self.assertEqual(len(broker.executed), 1, "executed once, never twice")

    def test_full_and_partial_closes(self):
        for look in self.LATE_LOOKS:
            for label, volume, call in CLOSE_CASES:
                with self.subTest(f"{label}/look{look}"):
                    broker = self.use(FakeBroker(["timeout_executed", "done"]))
                    broker.add_position(4242, broker.POSITION_TYPE_BUY, volume, comment="USDJPY_swing")
                    broker.appear_on_look = look
                    self.assertIsInstance(call(_bare_client()), OrderStateUnknown)
                    self.assertEqual(len(broker.sent), 1)
                    self.assertEqual(len(broker.executed), 1, "closed once, never twice")
                    for _ in range(look):  # let the late execution show up: the position is reduced by 0.1, once
                        broker.positions_get(ticket=4242)
                    remaining = broker.positions[4242].volume if 4242 in broker.positions else 0.0
                    self.assertAlmostEqual(remaining, round(volume - 0.1, 8))

    def test_more_checks_still_find_a_late_execution(self):
        # the check settings only help to find the execution; they never lead to a resend
        for label, call in ORDER_KINDS:
            with self.subTest(label):
                broker = self.use(FakeBroker(["timeout_executed", "done"]))
                broker.appear_on_look = 5
                client = _bare_client()
                client._RESEND_RECHECK_COUNT = 5
                suc, ticket = call(client)
                self.assertTrue(suc)
                self.assertEqual(ticket, broker.next_ticket)
                self.assertEqual(len(broker.sent), 1)
        for label, volume, call in CLOSE_CASES:
            with self.subTest(label):
                broker = self.use(FakeBroker(["timeout_executed", "done"]))
                broker.add_position(4242, broker.POSITION_TYPE_BUY, volume, comment="USDJPY_swing")
                broker.appear_on_look = 5
                client = _bare_client()
                client._RESEND_RECHECK_COUNT = 5
                self.assertTrue(call(client))
                self.assertEqual(len(broker.sent), 1)


class TestRepliesThatProveNoExecution(_GuardCase):
    """Only a reply that proves the request wasn't executed allows a resend (REJECT); others don't resend."""

    def test_reject_is_resent_as_before(self):
        for label, call in ORDER_KINDS:
            with self.subTest(label):
                broker = self.use(FakeBroker(["reject", "done"]))
                suc, ticket = call(_bare_client())
                self.assertTrue(suc)
                self.assertEqual(len(broker.sent), 2)
                self.assertEqual(len(broker.executed), 1)
                self.assertEqual(ticket, broker.next_ticket)
        for label, volume, call in CLOSE_CASES:
            with self.subTest(label):
                broker = self.use(FakeBroker(["reject", "done"]))
                broker.add_position(4242, broker.POSITION_TYPE_BUY, volume, comment="USDJPY_swing")
                self.assertTrue(call(_bare_client()))
                self.assertEqual(len(broker.sent), 2)
                self.assertEqual(len(broker.executed), 1)

    def test_reject_with_a_ticket_is_checked_and_not_resent(self):
        # QA2: master resent REJECT only when result.order == 0. A REJECT that carries a ticket may hide an
        # execution, so it is checked like a timeout: found -> success, otherwise unknown; sent once either way.
        for executed in (False, True):
            for label, call in ORDER_KINDS:
                with self.subTest(f"{label}/executed={executed}"):
                    broker = self.use(FakeBroker([(10006, executed, True), "done"]))
                    suc, detail = call(_bare_client())
                    self.assertEqual(len(broker.sent), 1)
                    self.assertEqual(len(broker.executed), int(executed))
                    if executed:
                        self.assertTrue(suc)
                        self.assertEqual(detail, broker.next_ticket)
                    else:
                        self.assertFalse(suc)
                        self.assertIsInstance(detail, OrderStateUnknown)
            for label, volume, call in CLOSE_CASES:
                with self.subTest(f"{label}/executed={executed}"):
                    broker = self.use(FakeBroker([(10006, executed, True), "done"]))
                    broker.add_position(4242, broker.POSITION_TYPE_BUY, volume, comment="USDJPY_swing")
                    detail = call(_bare_client())
                    self.assertEqual(len(broker.sent), 1)
                    self.assertEqual(len(broker.executed), int(executed))
                    if executed:
                        self.assertTrue(detail)
                        self.assertNotIsInstance(detail, OrderStateUnknown)
                    else:
                        self.assertIsInstance(detail, OrderStateUnknown)

    def test_reject_without_a_ticket_is_still_resent(self):
        # the (10006, False) reply has order == 0, like "reject": resent, as in master
        broker = self.use(FakeBroker([(10006, False), "done"]))
        suc, ticket = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 2)
        self.assertEqual(len(broker.executed), 1)
        self.assertEqual(ticket, broker.next_ticket)

    def test_reject_then_timeout_is_not_resent_again(self):
        broker = self.use(FakeBroker(["reject", "timeout", "done"]))
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertIsInstance(detail, OrderStateUnknown)
        self.assertEqual(len(broker.sent), 2)
        broker = self.use(FakeBroker(["reject", "timeout_executed", "done"]))
        suc, ticket = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 2)
        self.assertEqual(len(broker.executed), 1)
        self.assertEqual(ticket, broker.next_ticket)

    def test_other_not_executed_replies_fail_plainly_without_resend(self):
        # as before: a plain error string, no account check, no resend
        for code in (10004, 10007, 10016, 10018, 10019, 10020, 10024):
            with self.subTest(code):
                self.sleep.reset_mock()
                broker = self.use(FakeBroker([(code, False), "done"]))
                suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
                self.assertFalse(suc)
                self.assertNotIsInstance(detail, OrderStateUnknown)
                self.assertEqual(len(broker.sent), 1)
                self.sleep.assert_not_called()

    def test_ambiguous_replies_are_checked_and_never_resent(self):
        # ERROR, TIMEOUT, ORDER_CHANGED, LOCKED, CONNECTION and codes not in MT5's list leave execution unknown
        for code in (10011, 10012, 10023, 10028, 10031, 99999):
            for executed in (False, True):
                with self.subTest(f"{code}/executed={executed}"):
                    broker = self.use(FakeBroker([(code, executed), "done"]))
                    suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
                    self.assertEqual(len(broker.sent), 1)
                    if executed:
                        self.assertTrue(suc)
                        self.assertEqual(detail, broker.next_ticket)
                    else:
                        self.assertFalse(suc)
                        self.assertIsInstance(detail, OrderStateUnknown)

    def test_modify_request_with_a_ticketed_reject_is_not_resent_as_in_master(self):
        broker = self.use(FakeBroker([(10006, False, True), "done"]))
        with patch("finance_client.client_base.ClientBase.cancel_order", return_value=True):
            _bare_client().cancel_order(5001)
        self.assertEqual(len(broker.sent), 1)

    def test_modify_requests_still_retry_on_timeout_and_reject(self):
        for outcome in ("timeout", "connection", "reject"):
            with self.subTest(outcome):
                broker = self.use(FakeBroker([outcome, "done"]))
                with patch("finance_client.client_base.ClientBase.cancel_order", return_value=True):
                    self.assertTrue(_bare_client().cancel_order(5001))
                self.assertEqual(len(broker.sent), 2)


if __name__ == "__main__":
    unittest.main()
