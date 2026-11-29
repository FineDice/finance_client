import os
import random
import sys
import tempfile
import time
import unittest

import numpy as np
import pandas as pd

os.environ["FC_DEBUG"] = "true"
try:
    import finance_client
except ImportError:
    module_path = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    sys.path.append(module_path)

import finance_client.frames as Frame
from finance_client import ORDER_TYPE, db
from finance_client.client_base import ClientBase

OHLC_COLUMNS = ["Open", "High", "Low", "Close"]


class TestClient(ClientBase):
    def __init__(
        self,
        free_margin=1000000,
        indicater_processes: list = None,
        do_render=False,
        pre_processes: list = None,
        frame: int = Frame.MIN5,
        provider="Default",
        storage=None,
    ):
        if storage is None:
            base_path = os.path.dirname(__file__)
            self.storage_file_path = os.path.abspath(os.path.join(base_path, f"test_storage.json"))
            # remove existing storage file to start fresh for each test
            if os.path.exists(self.storage_file_path):
                os.remove(self.storage_file_path)
            storage = db.PositionFileStorage(provider="TestClient", username=None, positions_path=self.storage_file_path)
            self.open_orders = []
            self.positions = []
        # keep trade logs per client, otherwise daily PnL includes trades of previous tests
        self._log_dir = tempfile.TemporaryDirectory()
        log_storage = db.LogCSVStorage(
            provider,
            username=storage.username,
            trade_log_path=os.path.join(self._log_dir.name, "finance_trade_log.csv"),
            account_history_path=os.path.join(self._log_dir.name, "finance_account_history.csv"),
        )
        super().__init__(
            free_margin=free_margin,
            provider=provider,
            ohlc_columns=OHLC_COLUMNS,
            idc_process=indicater_processes,
            pre_process=pre_processes,
            frame=frame,
            do_render=do_render,
            storage=storage,
            log_storage=log_storage,
        )
        self.data = pd.DataFrame.from_dict(
            {
                "Open": [100 + open - 1 for open in range(0, 1000)],
                "High": [110 + high for high in range(0, 1000)],
                "Low": [90 + low for low in range(0, 1000)],
                "Close": [100 + close for close in range(0, 1000)],
            }
        )
        self.step_index = 200

    def get_additional_params(self):
        return {}

    def _get_ohlc_from_client(self, length, symbols, frame, columns, index, grouped_by_symbol):
        if length is None:
            length = 10
        if index is None:
            df = self.data.iloc[self.step_index - length + 1 : self.step_index + 1]
            self.step_index += 1
        else:
            df = self.data.iloc[index - length : index]
        return df

    def get_future_rates(self, interval) -> pd.DataFrame:
        return self.data.iloc[self.step_index + interval]

    def get_current_ask(self, symbols: list = None) -> float:
        min_value = self.data.loc[self.step_index, "Open"]
        max_value = self.data.loc[self.step_index, "High"]
        return random.randrange(min_value, max_value)

    def get_current_bid(self, symbols: list = None) -> float:
        min_value = self.data.loc[self.step_index, "Low"]
        max_value = self.data.loc[self.step_index, "Open"]
        return random.randrange(min_value, max_value)

    def _market_buy(self, symbol, price, volume, tp, sl, option_info=None):
        return True, None

    def _market_sell(self, symbol, price, volume, tp, sl, option_info=None):
        return True, None

    def _buy_to_close(self, symbol, ask_rate, volume, option_info=None, result=None):
        return True

    def _sell_to_close(self, symbol, bid_rate, volume, option_info=None, result=None):
        return True

    def _buy_limit(self, symbol, price, volume, tp, sl, order_number, *args, **kwargs):
        return True, random.randrange(1000000, 9999999)

    def _sell_limit(self, symbol, price, volume, tp, sl, order_number, *args, **kwargs):
        return True, random.randrange(1000000, 9999999)

    def _buy_stop(self, symbol, price, volume, tp, sl, order_number, *args, **kwargs):
        return True, random.randrange(1000000, 9999999)

    def _sell_stop(self, symbol, price, volume, tp, sl, order_number, *args, **kwargs):
        return True, random.randrange(1000000, 9999999)

    def get_params(self) -> dict:
        print("Need to implement get_params")

    # defined by the actual client for dataset or env
    def close_client(self):
        pass

    def get_next_tick(self, frame=5):
        print("Need to implement get_next_tick")

    def reset(self, mode=None):
        print("Need to implement reset")

    @property
    def max(self):
        print("Need to implement max")
        return 1

    @property
    def min(self):
        print("Need to implement min")
        return -1

    def __len__(self):
        return super().__len__()


class TestMultiClient(TestClient):
    def __init__(
        self,
        free_margin=1000000,
        do_render=False,
    ):
        base_path = os.path.dirname(__file__)
        self.storage_file_path = os.path.abspath(os.path.join(base_path, f"test_multi_storage.json"))
        if os.path.exists(self.storage_file_path):
            os.remove(self.storage_file_path)
        storage = db.PositionFileStorage(provider="TestClient", username=None, positions_path=self.storage_file_path)

        super().__init__(
            free_margin=free_margin,
            provider="Default",
            indicater_processes=None,
            pre_processes=None,
            frame=Frame.MIN5,
            do_render=do_render,
            storage=storage,
        )
        uj_data = pd.DataFrame.from_dict(
            {
                "Open": [100 + open - 1 for open in range(0, 1000)],
                "High": [110 + high - 1 for high in range(0, 1000)],
                "Low": [90 + low - 1 for low in range(0, 1000)],
                "Close": [100 + close - 1 for close in range(0, 1000)],
            }
        )
        ua_data = pd.DataFrame.from_dict(
            {
                "Open": [1.0 + (open - 1) * 0.01 for open in range(0, 1000)],
                "High": [110 + high * 0.01 for high in range(0, 1000)],
                "Low": [90 + low * 0.01 for low in range(0, 1000)],
                "Close": [100 + close * 0.01 for close in range(0, 1000)],
            }
        )
        self.data = pd.concat([uj_data, ua_data], keys=["USDJPY", "USDAUD"], axis=1)
        self.step_index = 200

    def _get_ohlc_from_client(self, length, symbols, frame, columns, index, grouped_by_symbol):
        if length is None:
            length = 10
        if index is None:
            df = self.data.loc[self.step_index - length + 1 : self.step_index + 1, symbols]
            self.step_index += 1
        else:
            df = self.data[symbols].loc[index - length : index, symbols]
        return df

    def get_future_rates(self, interval) -> pd.DataFrame:
        return self.data.iloc[self.step_index + interval]

    def get_current_ask(self, symbols=None) -> pd.Series:
        if symbols is None:
            symbols = ["USDJPY", "USDAUD"]
        prices = []
        for symbol in symbols:
            price = np.mean([self.data.loc[self.step_index, (symbol, "Open")], self.data.loc[self.step_index, (symbol, "High")]])
            prices.append(price)
        return pd.Series(prices, index=symbols)

    def get_current_bid(self, symbols=None) -> float:
        if symbols is None:
            symbols = ["USDJPY", "USDAUD"]
        prices = []
        for symbol in symbols:
            price = np.mean([self.data.loc[self.step_index, (symbol, "Open")], self.data.loc[self.step_index, (symbol, "Low")]])
            prices.append(price)
        return pd.Series(prices, index=symbols)


class TestBaseClient(unittest.TestCase):

    def setUp(self):
        # clean up before each test
        base_path = os.path.dirname(os.getcwd())
        if os.path.exists(f"{base_path}/unit_test.db"):
            os.remove(f"{base_path}/unit_test.db")
        if os.path.exists(f"{base_path}/logs/finance_trade_log.csv"):
            os.remove(f"{base_path}/logs/finance_trade_log.csv")
        if os.path.exists(f"{base_path}/logs/finance_account_history.csv"):
            os.remove(f"{base_path}/logs/finance_account_history.csv")
        default_positions_path = os.path.abspath(f"{base_path}/user/__none__/positions.json")
        if os.path.exists(default_positions_path):
            os.remove(default_positions_path)

        if os.path.exists(f"{base_path}/tests/unit_test.db"):
            os.remove(f"{base_path}/tests/unit_test.db")
        if os.path.exists(f"{base_path}/tests/logs/finance_trade_log.csv"):
            os.remove(f"{base_path}/tests/logs/finance_trade_log.csv")
        if os.path.exists(f"{base_path}/tests/logs/finance_account_history.csv"):
            os.remove(f"{base_path}/tests/logs/finance_account_history.csv")
        default_positions_path = os.path.abspath(f"{base_path}/tests/user/__none__/positions.json")
        if os.path.exists(default_positions_path):
            os.remove(default_positions_path)

    def test_get_rates_wo_plot(self):
        client = TestClient(do_render=False)
        rates = client.get_ohlc(None, 100)
        self.assertEqual(len(rates["Open"]), 100)

    def test_get_ohlc_columns(self):
        client = TestClient(do_render=False)
        ohlc_dict = client.get_ohlc_columns()
        self.assertEqual(ohlc_dict["Open"], "Open")
        self.assertEqual(ohlc_dict["High"], "High")
        self.assertEqual(ohlc_dict["Low"], "Low")
        self.assertEqual(ohlc_dict["Close"], "Close")

    def test_get_symbols(self):
        client = TestClient(do_render=False)
        symbols = client.get_symbols()
        self.assertEqual(len(symbols), 0)

    # E2E test for trading simulation with market order
    def test_trading_simulation(self):
        free_margin = 100000
        client = TestClient(free_margin=free_margin, do_render=True)
        suc, position = client.open_trade(is_buy=True, volume=100.0, symbol="USDJPY")
        for i in range(0, 5):
            client.get_ohlc(None, 100)
            # check if diagonal graph is shown
            time.sleep(1)
        long, short = client.get_portfolio()
        self.assertEqual(len(long), 1, f"Long position should be 1: {long}")
        current_free_margin = client.get_free_margin()
        self.assertLess(current_free_margin, free_margin)
        used_margin = client.get_used_margin()
        self.assertEqual(used_margin, 100000 * position.volume * position.price / 25)
        profit = client.get_profit_loss()
        self.assertNotEqual(profit, 0.0)
        balance = client.get_balance()
        self.assertEqual(balance, 100000)
        daily_profit = client.get_daily_realized_pnl()
        self.assertEqual(daily_profit, 0.0)

        close_result = client.close_position(id=position.id)
        self.assertTrue(close_result.error is False)
        self.assertNotEqual(close_result.profit, 0.0)

        current_free_margin_after_close = client.get_free_margin()
        self.assertEqual(current_free_margin_after_close, free_margin + close_result.profit)
        used_margin_after_close = client.get_used_margin()
        self.assertEqual(used_margin_after_close, 0.0)
        profit_after_close = client.get_profit_loss()
        self.assertEqual(profit_after_close, 0.0)
        balance_after_close = client.get_balance()
        self.assertEqual(balance_after_close, free_margin + close_result.profit)
        daily_profit_after_close = client.get_daily_realized_pnl()
        self.assertEqual(daily_profit_after_close, close_result.profit)

    def test_pending_order(self):
        free_margin = 100000
        client = TestClient(free_margin=free_margin, do_render=True)
        ask_price = client.get_current_ask()
        suc, position = client.open_trade(
            is_buy=True,
            volume=100.0,
            symbol="USDJPY",
            price=ask_price + 20,
            order_type=ORDER_TYPE.stop,
            tp=ask_price + 50,
            sl=ask_price - 50,
        )
        self.assertTrue(suc, "pending order placement should be successful")
        # advance until order is triggered
        client.get_ohlc(None, 100)
        orders = client._open_orders
        self.assertEqual(len(orders), 1, f"orders should be 1 after pending order is triggered: {orders}")
        current_free_margin = client.get_free_margin()
        self.assertEqual(current_free_margin, free_margin, "free margin should not change until pending order is closed")
        count = 0
        while len(client._open_orders) > 0:
            client.get_ohlc(None, 100)
            time.sleep(1)
            count += 1
            if count > 20:
                self.fail("pending order is not closed after 20 iterations")

        positions = client.get_positions()
        self.assertEqual(len(positions), 1, f"long position should be 1: {positions}")
        count = 0
        while len(positions) > 0:
            client.get_ohlc(None, 100)
            time.sleep(1)
            positions = client.get_positions()
            count += 1
            if count > 20:
                self.fail("position is not closed after 20 iterations")
        positions = client.get_positions()
        if len(positions) != 0:
            self.fail("all positions should be closed")

    def test_close_after_pending_order(self):
        free_margin = 100000
        client = TestClient(free_margin=free_margin, do_render=True)
        ask_price = client.get_current_ask()
        suc, position = client.open_trade(
            is_buy=True,
            volume=100.0,
            symbol="USDJPY",
            price=ask_price + 20,
            order_type=ORDER_TYPE.stop,
            tp=ask_price + 50,
            sl=ask_price - 50,
        )
        self.assertTrue(suc, "pending order placement should be successful")
        # advance until order is triggered
        client.get_ohlc(None, 100)
        orders = client._open_orders
        self.assertEqual(len(orders), 1, f"orders should be 1 after pending order is triggered: {orders}")
        # current_free_margin, in_use, profit = client.get_free_margin()
        # self.assertGreater(in_use, 0)
        count = 0
        while len(client._open_orders) > 0:
            client.get_ohlc(None, 100)
            time.sleep(1)
            count += 1
            if count > 20:
                self.fail("pending order is not closed after 20 iterations")
        # current_free_margin, in_use, profit = client.get_free_margin()
        # self.assertEqual(in_use, 0)
        positions = client.get_positions()
        self.assertEqual(len(positions), 1, f"long position should be 1: {positions}")
        position = positions[0]
        close_result = client.close_position(position=position)
        # no error means position is closed successfully
        self.assertTrue(close_result.error is False)
        self.assertNotEqual(close_result.profit, 0)

    # Multiindex without symbol
    def test_multi_ohlc_columns(self):
        client = TestMultiClient(do_render=False)
        ohlc_dict = client.get_ohlc_columns()
        self.assertEqual(ohlc_dict["Open"], "Open")
        self.assertEqual(ohlc_dict["High"], "High")
        self.assertEqual(ohlc_dict["Low"], "Low")
        self.assertEqual(ohlc_dict["Close"], "Close")

    def test_multi_symbols(self):
        client = TestMultiClient(do_render=False)
        symbols = client.get_symbols()
        self.assertEqual(len(symbols), 2, f"Symbols should be 2: {symbols}")
        self.assertEqual(symbols[0], "USDJPY")
        self.assertEqual(symbols[1], "USDAUD")

    # Multiindex with 1 symbol
    def test_multi_et_rates_wo_plot(self):
        client = TestMultiClient(do_render=False)
        rates = client.get_ohlc("USDJPY", 100)
        self.assertEqual(len(rates["Open"]), 100)

    def test_multi_get_ohlc_columns(self):
        client = TestMultiClient(do_render=False)
        ohlc_dict = client.get_ohlc_columns("USDJPY")
        self.assertEqual(ohlc_dict["Open"], "Open")
        self.assertEqual(ohlc_dict["High"], "High")
        self.assertEqual(ohlc_dict["Low"], "Low")
        self.assertEqual(ohlc_dict["Close"], "Close")

    def test_multi_trading_simulation(self):
        free_margin = 100000
        client = TestClient(free_margin=free_margin, do_render=True)
        suc, long_position = client.open_trade(is_buy=True, volume=100.0, symbol="USDJPY")
        for i in range(0, 5):
            client.get_ohlc(None, 100)
            # check if diagonal graph is shown
            time.sleep(1)
        suc, short_position = client.open_trade(is_buy=False, volume=100.0, symbol="USDAUD")
        for i in range(0, 5):
            client.get_ohlc(None, 100)
            # check if diagonal graph is shown
            time.sleep(1)
        long, short = client.get_portfolio()
        self.assertEqual(len(long), 1)
        self.assertEqual(len(short), 1)
        # current_free_margin, in_use, profit = client.account.free_margin()
        # free_margin caliculation is removed
        # self.assertLess(current_free_margin, free_margin)
        # self.assertGreater(in_use, 0)
        closed_result = client.close_position(id=long_position.id)
        self.assertTrue(closed_result.error is False)
        self.assertNotEqual(closed_result.profit, 0)
        short_close_result = client.close_position(id=short_position.id)
        self.assertTrue(short_close_result.error is False)
        self.assertNotEqual(short_close_result.profit, 0)

    def test_multi_get_current_ask(self):
        client = TestMultiClient(do_render=False)
        ask_rates = client.get_current_ask()
        self.assertIsInstance(ask_rates, pd.Series)
        self.assertEqual(len(ask_rates), 2)
        self.assertIn("USDJPY", ask_rates.index)
        self.assertIn("USDAUD", ask_rates.index)

    def test_multi_get_current_bid(self):
        client = TestMultiClient(do_render=False)
        bid_rate = client.get_current_bid()
        self.assertIsInstance(bid_rate, pd.Series)

    def test_multi_get_future_rates(self):
        client = TestMultiClient(do_render=False)
        future_rates = client.get_future_rates(10)
        self.assertIsInstance(future_rates, pd.Series)
        self.assertIn(("USDJPY", "Open"), future_rates.index)
        self.assertIn(("USDAUD", "Open"), future_rates.index)

    def test_multi_get_ohlc(self):
        client = TestMultiClient(do_render=False)
        ohlc = client.get_ohlc(symbols=["USDJPY", "USDAUD"], length=10)
        self.assertIsInstance(ohlc, pd.DataFrame)
        self.assertIn(("USDJPY", "Open"), ohlc.columns)
        self.assertIn(("USDAUD", "Open"), ohlc.columns)
        self.assertEqual(len(ohlc), 10)

    def test_multi_get_ohlc_single_symbol(self):
        client = TestMultiClient(do_render=False)
        ohlc = client.get_ohlc(symbols=["USDJPY"], length=10)
        self.assertIsInstance(ohlc, pd.DataFrame)
        self.assertIn(("USDJPY", "Open"), ohlc.columns)
        self.assertNotIn(("USDAUD", "Open"), ohlc.columns)
        self.assertEqual(len(ohlc), 10)

    def test_multi_get_ohlc_no_symbol(self):
        client = TestMultiClient(do_render=False)
        ohlc = client.get_ohlc(length=10)
        self.assertIsInstance(ohlc, pd.DataFrame)
        self.assertIn(("USDJPY", "Open"), ohlc.columns)
        self.assertIn(("USDAUD", "Open"), ohlc.columns)
        self.assertEqual(len(ohlc), 10)

    def test_multi_get_ohlc_none_symbol(self):
        client = TestMultiClient(do_render=False)
        ohlc = client.get_ohlc(symbols=None, length=10)
        self.assertIsInstance(ohlc, pd.DataFrame)
        self.assertIn(("USDJPY", "Open"), ohlc.columns)
        self.assertIn(("USDAUD", "Open"), ohlc.columns)
        self.assertEqual(len(ohlc), 10)

    def tearDown(self):
        # clean up after each test
        base_path = os.path.dirname(os.getcwd())
        if os.path.exists(f"{base_path}/unit_test.db"):
            os.remove(f"{base_path}/unit_test.db")
        if os.path.exists(f"{base_path}/logs/finance_trade_log.csv"):
            os.remove(f"{base_path}/logs/finance_trade_log.csv")
        if os.path.exists(f"{base_path}/logs/finance_account_history.csv"):
            os.remove(f"{base_path}/logs/finance_account_history.csv")
        default_positions_path = os.path.abspath(f"{base_path}/user/__none__/positions.json")
        if os.path.exists(default_positions_path):
            os.remove(default_positions_path)

        if os.path.exists(f"{base_path}/tests/unit_test.db"):
            os.remove(f"{base_path}/tests/unit_test.db")
        if os.path.exists(f"{base_path}/tests/logs/finance_trade_log.csv"):
            os.remove(f"{base_path}/tests/logs/finance_trade_log.csv")
        if os.path.exists(f"{base_path}/tests/logs/finance_account_history.csv"):
            os.remove(f"{base_path}/tests/logs/finance_account_history.csv")
        default_positions_path = os.path.abspath(f"{base_path}/tests/user/__none__/positions.json")
        if os.path.exists(default_positions_path):
            os.remove(default_positions_path)


class _StepIndexClient(TestClient):
    """TestClient with auto_step_index, recording the value seen while data is fetched."""

    def __init__(self, fail=False):
        super().__init__()
        self.auto_step_index = True
        self.fail = fail
        self.seen_auto_step_index = []

    def _get_ohlc_from_client(self, *args, **kwargs):
        self.seen_auto_step_index.append(self.auto_step_index)
        if self.fail:
            raise RuntimeError("data source unavailable")
        return super()._get_ohlc_from_client(*args, **kwargs)


class TestGetOhlc(unittest.TestCase):
    """Tests for disable_step and for the training data path (a list of indices) of get_ohlc."""

    def test_disable_step_without_auto_step_index(self):
        """Clients which don't have their own step index (e.g. MT5Client) must accept disable_step."""
        client = TestClient()
        ohlc = client.get_ohlc(length=10, disable_step=True)
        self.assertEqual(len(ohlc), 10)

    def test_disable_step_is_temporary(self):
        for index in (None, [100, 200]):
            for fail in (False, True):
                with self.subTest(index=index, fail=fail):
                    client = _StepIndexClient(fail=fail)
                    client.get_ohlc(length=10, index=index, disable_step=True)
                    self.assertTrue(client.seen_auto_step_index)
                    self.assertFalse(any(client.seen_auto_step_index))
                    self.assertTrue(client.auto_step_index)

    def test_training_data(self):
        client = TestClient()
        data = client.get_ohlc(length=10, index=[100, 200])
        self.assertIsInstance(data, np.ndarray)
        self.assertEqual(data.shape, (2, 10, 4))
        np.testing.assert_array_equal(data[0], client.data.iloc[90:100].values)
        np.testing.assert_array_equal(data[1], client.data.iloc[190:200].values)

    def test_training_data_with_indicater_process(self):
        rsi = finance_client.fprocess.RSIProcess(ohlc_column_name=OHLC_COLUMNS)
        client = TestClient(indicater_processes=[rsi])
        data = client.get_ohlc(length=10, index=[100, 200])
        self.assertIsInstance(data, np.ndarray)
        self.assertEqual(data.shape, (2, 10, 4 + len(rsi.columns)))

    def test_training_data_failure_returns_empty_dataframe(self):
        client = _StepIndexClient(fail=True)
        data = client.get_ohlc(length=10, index=[100, 200])
        self.assertIsInstance(data, pd.DataFrame)
        self.assertTrue(data.empty)


class TestRiskOptionIntegration(unittest.TestCase):
    """Tests for risk_option integration in open_trade and smart_order."""

    def _make_client(self):
        return TestClient(free_margin=1_000_000)

    def _make_atr_risk(self, atr_multiplier=2.0):
        from finance_client.risk_manager.risk_options.atr import ATRRisk

        return ATRRisk(percent=1.0, atr_multiplier=atr_multiplier, rr_ratio=2.0, ohlc_columns=OHLC_COLUMNS)

    # --- open_trade ---

    def test_open_trade_without_volume_uses_risk_option(self):
        """open_trade with volume=None should auto-calculate volume from self.risk_option."""
        client = self._make_client()
        client.risk_option = self._make_atr_risk()
        suc, position = client.open_trade(is_buy=True, symbol="USDJPY")
        self.assertTrue(suc)
        self.assertIsNotNone(position)
        self.assertGreater(position.volume, 0)

    def test_open_trade_without_volume_raises_when_no_risk_option(self):
        """open_trade with volume=None and no risk_option should raise ValueError."""
        client = self._make_client()
        with self.assertRaises(ValueError):
            client.open_trade(is_buy=True, symbol="USDJPY")

    def test_open_trade_fills_sl_from_risk_option(self):
        """When sl is None, open_trade should fill it from the RiskResult."""
        client = self._make_client()
        client.risk_option = self._make_atr_risk()
        suc, position = client.open_trade(is_buy=True, symbol="USDJPY")
        self.assertTrue(suc)
        self.assertIsNotNone(position.sl)

    def test_open_trade_fills_tp_from_risk_option(self):
        """When tp is None, open_trade should fill it from the RiskResult."""
        client = self._make_client()
        client.risk_option = self._make_atr_risk()
        suc, position = client.open_trade(is_buy=True, symbol="USDJPY")
        self.assertTrue(suc)
        self.assertIsNotNone(position.tp)

    def test_open_trade_explicit_sl_not_overridden(self):
        """An explicitly provided sl must not be overridden by the risk option."""
        client = self._make_client()
        client.risk_option = self._make_atr_risk()
        explicit_sl = 100.0
        suc, position = client.open_trade(is_buy=True, symbol="USDJPY", sl=explicit_sl)
        self.assertTrue(suc)
        self.assertEqual(position.sl, explicit_sl)

    # --- smart_order ---

    def test_smart_order_uses_self_risk_option(self):
        """smart_order with no risk_option arg should use self.risk_option."""
        client = self._make_client()
        client.risk_option = self._make_atr_risk()
        suc, position = client.smart_order(is_buy=True, symbol="USDJPY")
        self.assertTrue(suc)
        self.assertIsNotNone(position)

    def test_smart_order_uses_provided_risk_option(self):
        """smart_order with risk_option arg should use it even when self.risk_option is None."""
        client = self._make_client()
        suc, position = client.smart_order(is_buy=True, symbol="USDJPY", risk_option=self._make_atr_risk())
        self.assertTrue(suc)
        self.assertIsNotNone(position)

    def test_smart_order_temporary_risk_option_does_not_persist(self):
        """After smart_order, self.risk_option must be restored to its original value."""
        client = self._make_client()
        self.assertIsNone(client.risk_option)
        client.smart_order(is_buy=True, symbol="USDJPY", risk_option=self._make_atr_risk())
        self.assertIsNone(client.risk_option)

    def test_smart_order_temporary_overrides_self_risk_option(self):
        """The risk_option arg should take priority over self.risk_option for that trade."""
        default_risk = self._make_atr_risk(atr_multiplier=2.0)
        temp_risk = self._make_atr_risk(atr_multiplier=1.0)
        client = self._make_client()
        client.risk_option = default_risk
        client.smart_order(is_buy=True, symbol="USDJPY", risk_option=temp_risk)
        # self.risk_option must be the original default after the call
        self.assertIs(client.risk_option, default_risk)

    def test_smart_order_raises_when_no_risk_option(self):
        """smart_order with no risk_option set anywhere should raise ValueError."""
        client = self._make_client()
        with self.assertRaises(ValueError):
            client.smart_order(is_buy=True, symbol="USDJPY")

    def test_open_trade_passes_ohlc_df_to_risk_option(self):
        """ohlc_df passed to open_trade should be forwarded to risk_option.calculate()."""
        received = {}

        from finance_client.risk_manager.model import RiskContext, RiskResult
        from finance_client.risk_manager.risk_options.atr import ATRRisk

        class _CapturingRisk(ATRRisk):
            def calculate(self, context, ohlc_df=None):
                received["ohlc_df"] = ohlc_df
                return super().calculate(context, ohlc_df=ohlc_df)

        risk = _CapturingRisk(percent=1.0, atr_multiplier=2.0, rr_ratio=2.0, ohlc_columns=OHLC_COLUMNS)
        client = self._make_client()
        client.risk_option = risk

        ohlc_df = client.data.iloc[:10]
        client.open_trade(is_buy=True, symbol="USDJPY", ohlc_df=ohlc_df)

        self.assertIs(received["ohlc_df"], ohlc_df)

    def test_smart_order_passes_ohlc_df_to_risk_option(self):
        """ohlc_df passed to smart_order should be forwarded to risk_option.calculate()."""
        received = {}

        from finance_client.risk_manager.risk_options.atr import ATRRisk

        class _CapturingRisk(ATRRisk):
            def calculate(self, context, ohlc_df=None):
                received["ohlc_df"] = ohlc_df
                return super().calculate(context, ohlc_df=ohlc_df)

        risk = _CapturingRisk(percent=1.0, atr_multiplier=2.0, rr_ratio=2.0, ohlc_columns=OHLC_COLUMNS)
        client = self._make_client()
        client.risk_option = risk

        ohlc_df = client.data.iloc[:10]
        client.smart_order(is_buy=True, symbol="USDJPY", ohlc_df=ohlc_df)

        self.assertIs(received["ohlc_df"], ohlc_df)


if __name__ == "__main__":
    unittest.main()
