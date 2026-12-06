"""Offline tests: MT5Client must not execute an order twice when it resends after a timeout.

A TRADE_RETCODE_TIMEOUT/CONNECTION/REJECT reply was resent up to 3 times without looking at the
account, so an order the broker had executed despite the timeout reply was executed again. Before a
resend the client now checks the account: executed -> no resend; not executed -> resend; can't tell
-> no resend and an OrderStateUnknown failure. MetaTrader5 is a stub/fake: nothing reaches a terminal.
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

    def test_timeout_not_executed_resends_once(self):
        for label, call in ORDER_KINDS:
            with self.subTest(label):
                broker = self.use(FakeBroker(["timeout", "done"]))
                suc, ticket = call(_bare_client())
                self.assertTrue(suc)
                self.assertEqual(len(broker.sent), 2)
                self.assertEqual(len(broker.executed), 1)
                self.assertEqual(ticket, broker.next_ticket)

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

    def test_connection_error_is_guarded_too(self):
        broker = self.use(FakeBroker(["connection", "done"]))
        suc, _ = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.executed), 1)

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

    def test_gives_up_after_three_resends_when_never_executed(self):
        broker = self.use(FakeBroker(["timeout"] * 5))
        suc, detail = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertFalse(suc)
        self.assertNotIsInstance(detail, OrderStateUnknown)  # known: nothing was executed
        self.assertEqual(len(broker.sent), 4)
        self.assertEqual(len(broker.executed), 0)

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

    def test_rejected_matching_order_counts_as_not_executed(self):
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
        suc, _ = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 2)
        self.assertEqual(len(broker.executed), 1)

    def test_existing_orders_are_not_mistaken_for_the_new_one(self):
        broker = self.use(FakeBroker(["timeout", "done"]))
        # an identical earlier order of this client is already in the history
        broker.history.append(broker.make_order(4000, broker.ORDER_TYPE_BUY, 0.1, comment="USDJPY_swing", state=broker.ORDER_STATE_FILLED))
        suc, ticket = _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        self.assertTrue(suc)
        self.assertEqual(len(broker.sent), 2)
        self.assertNotEqual(ticket, 4000)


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

    def test_close_timeout_not_executed_is_resent(self):
        broker = self.use(FakeBroker(["timeout", "done"]))
        client = self._client_with_position(broker)
        result = client._buy_to_close(SYMBOL, 150.0, 0.1, result=4242)
        self.assertTrue(result)
        self.assertEqual(len(broker.sent), 2)
        self.assertAlmostEqual(broker.positions[4242].volume, 0.2)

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


if __name__ == "__main__":
    unittest.main()
