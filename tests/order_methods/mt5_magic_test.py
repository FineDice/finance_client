"""Offline tests: MT5Client magic number (caller-specified) and filled-order matching.

Without magic the requests and the ownership filter must stay exactly as before (comment ==
user_name; user_name None = the whole account). With magic, every order carries it and only
positions/orders/deals with that magic (and the comment, if user_name is set) are this client's.
MetaTrader5 is a stub/fake: nothing reaches a terminal.
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mt5_stub import FakeBroker, install  # noqa: E402

install()  # before finance_client.mt5 is imported

module_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
sys.path.insert(0, module_path)

from finance_client.mt5.client import MT5Client  # noqa: E402
from finance_client.position import ORDER_TYPE, POSITION_SIDE, Order  # noqa: E402

SYMBOL = "USDJPY"
MAGIC = 20261206


def _bare_client(user_name="USDJPY_swing", magic=None):
    client = object.__new__(MT5Client)
    client.user_name = user_name
    client.magic = magic
    client.back_test = False
    client.leverage = 25
    client._budget_cap = 100000.0
    client._open_orders = {}
    client._MT5Client__ignore_order = False
    return client


class _Case(unittest.TestCase):
    def setUp(self):
        p = patch("finance_client.mt5.client.sleep")
        p.start()
        self.addCleanup(p.stop)
        # get_positions syncs local storage in a thread; not under test here
        p = patch.object(MT5Client, "_update_client_positions")
        p.start()
        self.addCleanup(p.stop)
        self.broker = FakeBroker([])
        p = patch("finance_client.mt5.client.mt5", self.broker)
        p.start()
        self.addCleanup(p.stop)


class TestRequestsWithoutMagic(_Case):
    """No magic: the requests are the same as before this change."""

    def test_market_order_magic_0_and_comment_user_name(self):
        _bare_client()._market_buy(SYMBOL, 150.0, 0.1)
        req = self.broker.sent[-1]
        self.assertEqual(req["magic"], 0)
        self.assertEqual(req["comment"], "USDJPY_swing")

    def test_pending_orders_keep_the_per_order_number(self):
        c = _bare_client()
        c._buy_limit(SYMBOL, 149.5, 0.1, order_number=111)
        c._buy_stop(SYMBOL, 150.5, 0.1, None, None, order_number=222)
        c._sell_stop(SYMBOL, 149.5, 0.1, None, None, order_number=333)
        self.assertEqual([r["magic"] for r in self.broker.sent], [111, 222, 333])

    def test_sell_limit_unchanged(self):
        # as before: the per-order number goes in `order`, magic stays 0
        _bare_client()._sell_limit(SYMBOL, 150.5, 0.1, order_number=444)
        req = self.broker.sent[-1]
        self.assertEqual(req["magic"], 0)
        self.assertEqual(req["order"], 444)

    def test_close_magic_0(self):
        self.broker.add_position(4242, 0, 0.1, comment="USDJPY_swing")
        _bare_client()._sell_to_close(SYMBOL, 150.0, 0.1, result=4242)
        self.assertEqual(self.broker.sent[-1]["magic"], 0)

    def test_no_user_name_keeps_empty_comment(self):
        _bare_client(user_name=None)._market_buy(SYMBOL, 150.0, 0.1)
        self.assertEqual(self.broker.sent[-1]["comment"], "")


class TestRequestsWithMagic(_Case):

    def test_every_order_carries_the_client_magic(self):
        c = _bare_client(magic=MAGIC)
        c._market_buy(SYMBOL, 150.0, 0.1)
        c._market_sell(SYMBOL, 150.0, 0.1)
        c._buy_limit(SYMBOL, 149.5, 0.1, order_number=111)
        c._sell_limit(SYMBOL, 150.5, 0.1, order_number=444)
        c._buy_stop(SYMBOL, 150.5, 0.1, None, None, order_number=222)
        c._sell_stop(SYMBOL, 149.5, 0.1, None, None, order_number=333)
        self.broker.add_position(4242, 0, 0.1, comment="USDJPY_swing", magic=MAGIC)
        c._sell_to_close(SYMBOL, 150.0, 0.1, result=4242)
        self.assertEqual({r["magic"] for r in self.broker.sent}, {MAGIC})
        self.assertEqual({r["comment"] for r in self.broker.sent}, {"USDJPY_swing"})
        self.assertTrue(all(r.get("order") is None for r in self.broker.sent))

    def test_magic_without_user_name_gets_a_non_empty_comment(self):
        # an empty comment means a manual trade; a magic client's orders must not look like one
        _bare_client(user_name=None, magic=MAGIC)._market_buy(SYMBOL, 150.0, 0.1)
        comment = self.broker.sent[-1]["comment"]
        self.assertTrue(comment)
        self.assertLessEqual(len(comment), 31)

    def test_invalid_magic_is_rejected(self):
        for bad in (0, -1, 2**64, 1.5, True, "abc"):
            with self.subTest(bad):
                with self.assertRaises(ValueError):
                    MT5Client._validate_magic(bad)
        self.assertIsNone(MT5Client._validate_magic(None))
        self.assertEqual(MT5Client._validate_magic(7), 7)

    def test_constructor_takes_magic(self):
        self.broker.initialize = lambda *a, **k: True
        self.broker.account_info = lambda: SimpleNamespace(login=1, server="Fake-Demo", leverage=25)
        with patch("finance_client.client_base.ClientBase.__init__", return_value=None):
            c = MT5Client(1, "unused", "Fake-Demo", simulation=True, magic=MAGIC)
            self.assertEqual(c.magic, MAGIC)
            self.assertIsNone(MT5Client(1, "unused", "Fake-Demo", simulation=True).magic)
            with self.assertRaises(ValueError):
                MT5Client(1, "unused", "Fake-Demo", simulation=True, magic=0)


class TestOwnership(_Case):
    """Which live positions/orders/deals a client treats as its own."""

    def setUp(self):
        super().setUp()
        b = self.broker
        b.add_position(1, 0, 0.1, comment="USDJPY_swing", magic=0)  # this agent, no magic (today)
        b.add_position(2, 0, 0.1, comment="USDJPY_swing", magic=MAGIC)  # this agent, with magic
        b.add_position(3, 0, 0.1, comment="USDJPY_swing", magic=999)  # same comment, other magic
        b.add_position(4, 0, 0.1, comment="", magic=0)  # manual trade
        b.add_position(5, 0, 0.1, comment="EURUSD_daily", magic=MAGIC)  # other agent, same magic
        b.add_position(6, 0, 0.1, comment="magic_20261206", magic=MAGIC)  # magic client without user_name
        b.active.append(b.make_order(11, b.ORDER_TYPE_BUY_LIMIT, 0.1, price=149.0, comment="USDJPY_swing", magic=0))
        b.active.append(b.make_order(12, b.ORDER_TYPE_BUY_LIMIT, 0.1, price=149.0, comment="USDJPY_swing", magic=MAGIC))
        b.active.append(b.make_order(13, b.ORDER_TYPE_BUY_LIMIT, 0.1, price=149.0, comment="", magic=0))
        b.symbol_info = lambda s: SimpleNamespace(volume_min=0.01, point=0.001, digits=3, trade_contract_size=100000)

    def ids(self, client):
        return sorted(p.id for p in client.get_positions())

    def order_ids(self, client):
        return sorted(int(o.id) for o in client.get_orders())

    def test_without_magic_comment_decides_as_before(self):
        self.assertEqual(self.ids(_bare_client()), [1, 2, 3])
        self.assertEqual(self.order_ids(_bare_client()), [11, 12])

    def test_without_magic_and_user_name_sees_whole_account_as_before(self):
        self.assertEqual(self.ids(_bare_client(user_name=None)), [1, 2, 3, 4, 5, 6])

    def test_with_magic_comment_and_magic_must_match(self):
        self.assertEqual(self.ids(_bare_client(magic=MAGIC)), [2])
        self.assertEqual(self.order_ids(_bare_client(magic=MAGIC)), [12])

    def test_magic_without_user_name_matches_magic_only(self):
        self.assertEqual(self.ids(_bare_client(user_name=None, magic=MAGIC)), [2, 5, 6])

    def test_manual_trades_are_never_a_magic_clients(self):
        self.assertNotIn(4, self.ids(_bare_client(user_name=None, magic=MAGIC)))
        self.assertNotIn(13, self.order_ids(_bare_client(user_name=None, magic=MAGIC)))

    def test_budget_counts_only_own_positions(self):
        self.broker.order_calc_margin = lambda *a: 1000.0
        self.broker.account_info = lambda: SimpleNamespace(margin_free=10**9, equity=10**9, balance=10**9)
        self.assertAlmostEqual(_bare_client().get_free_margin(), 100000.0 - 3000.0)
        self.assertAlmostEqual(_bare_client(magic=MAGIC).get_free_margin(), 100000.0 - 1000.0)

    def test_recent_closed_trades_by_magic(self):
        import time

        def deal(position_id, entry, comment, magic):
            return SimpleNamespace(
                position_id=position_id,
                entry=entry,
                comment=comment,
                magic=magic,
                symbol=SYMBOL,
                time=int(time.time()),
                price=150.0,
                profit=1.0,
                type=1,
            )

        deals = [
            deal(100, 0, "USDJPY_swing", 0),
            deal(100, 1, "[sl 149.000]", 0),
            deal(200, 0, "USDJPY_swing", MAGIC),
            deal(200, 1, "[tp 151.000]", MAGIC),
        ]
        self.broker.history_deals_get = lambda *a, **k: deals
        self.broker.symbol_info_tick = lambda s: None
        ids_plain = [t["position_id"] for t in _bare_client().get_recent_closed_trades(hours=48)]
        ids_magic = [t["position_id"] for t in _bare_client(magic=MAGIC).get_recent_closed_trades(hours=48)]
        self.assertEqual(sorted(ids_plain), ["100", "200"])
        self.assertEqual(ids_magic, ["200"])


class TestFilledOrderMatching(_Case):
    """get_positions() drops cached limit/stop orders that became positions (the match never held before)."""

    def _order(self, ticket, magic_number):
        return Order(
            ORDER_TYPE.limit,
            POSITION_SIDE.long,
            SYMBOL,
            149.0,
            0.1,
            trade_unit=100000,
            leverage=25,
            tp=None,
            sl=None,
            id=str(ticket),
            magic_number=magic_number,
        )

    def test_order_matched_by_per_order_magic(self):
        c = _bare_client()
        c._open_orders = {"7001": self._order(7001, 555), "7002": self._order(7002, 556)}
        self.broker.add_position(8001, 0, 0.1, comment="USDJPY_swing", magic=555, identifier=8001)
        c.get_positions()
        self.assertEqual(list(c._open_orders), ["7002"])

    def test_order_matched_by_position_identifier(self):
        c = _bare_client(magic=MAGIC)
        c._open_orders = {"7001": self._order(7001, 555), "7002": self._order(7002, 556)}
        self.broker.add_position(7001, 0, 0.1, comment="USDJPY_swing", magic=MAGIC, identifier=7001)
        c.get_positions()
        self.assertEqual(list(c._open_orders), ["7002"])

    def test_shared_client_magic_does_not_drop_other_orders(self):
        c = _bare_client(magic=MAGIC)
        c._open_orders = {"7001": self._order(7001, MAGIC), "7002": self._order(7002, MAGIC)}
        self.broker.add_position(8001, 0, 0.1, comment="USDJPY_swing", magic=MAGIC, identifier=8001)
        c.get_positions()
        self.assertEqual(sorted(c._open_orders), ["7001", "7002"])

    def test_other_symbol_not_matched(self):
        c = _bare_client()
        c._open_orders = {"7001": self._order(7001, 555)}
        self.broker.add_position(8001, 0, 0.1, comment="USDJPY_swing", magic=555, symbol="EURUSD")
        c.get_positions()
        self.assertEqual(list(c._open_orders), ["7001"])


if __name__ == "__main__":
    unittest.main()
