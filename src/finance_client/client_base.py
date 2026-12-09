import datetime
import logging
import os
import random
import threading
import uuid
from abc import ABCMeta, abstractmethod
from typing import Any, List, Sequence, Union

import numpy as np
import pandas as pd

from finance_client.config.model import AccountRiskConfig, SymbolRiskConfig
from finance_client.risk_manager import RiskManager, RiskOption

from . import account, db
from . import frames as Frame
from . import graph
from .enum import OrderStateUnknown
from .position import ORDER_TYPE, POSITION_SIDE, ClosedResult, Order, Position

try:
    from .fprocess import fprocess
except ImportError:
    from . import fprocess

logger = logging.getLogger(__name__)


class ClientBase(metaclass=ABCMeta):

    simulation = False
    back_test = False
    # Whether get_ohlc should simulate limit/stop fills and TP/SL hits locally.
    # Live broker clients override this (see MT5Client).
    simulates_order_fills = True
    # Whether get_ohlc advances the step index. Set by clients which have one (see CSVClient);
    # get_ohlc(disable_step=True) turns it off temporarily.
    auto_step_index = False

    def __init__(
        self,
        free_margin=1000000.0,
        used_margin=0.0,
        provider: str = "Default",
        account_risk_config: str|AccountRiskConfig = None,
        symbol_risk_config: str|SymbolRiskConfig = None,
        symbols: List[str] = None,
        ohlc_columns: Union[tuple, list] = None,
        idc_process=None,
        pre_process=None,
        economic_keys=None,
        frame=None,
        start_index=0,
        observation_length=None,
        user_name: str = None,
        do_render=False,
        enable_trade_log=False,
        storage: db.PositionStorageBase = None,
        log_storage: db.LogStorageBase = None,
        risk_option: RiskOption = None,
        data_only: bool = False,
    ):
        """Base Class of Finance Client. Each Client should overwride required method.

        Args:
            free_margin (float, optional): initial free margin for trading. Defaults to 1000000.0.
            used_margin (float, optional): initial used margin for trading. Defaults to 0.0.
            provider (str, optional): Identity of provider. Specify to separate info (e.g. position) in DB. Defaults to "Default".
            account_risk_config (str|AccountRiskConfig, optional): account risk config to manage risk. Defaults to None.
            symbol_risk_config (str|SymbolRiskConfig, optional): symbol risk config to manage risk. It can be file path or SymbolRiskConfig object. Defaults to None.
            symbols (List[str], optional): list of symbols. Defaults to None.
            ohlc_columns (tuple, optional): column names of historical data. Defaults to ("Open", "High", "Low", "Close").
            idc_process (list[process], optional): indicator process to apply it when you get ohlc data. Defaults to None.
            pre_process (list[process], optional): pre process (e.g. standalization) to apply it when you get ohlc data. Defaults to None.
            economic_keys (list[str], optional): key name to add indicator values when you get ohlc data (experimental). Defaults to None.
            frame (int or Frame, optional): Default timeframe of OHLC. Defaults to None.
            start_index (int, optional): initial index of histrical data. Defaults to 0.
            observation_length (int, optional): default observation length to get training/trading data. Defaults to None.
            user_name (str, optional): user name to separate info (e.g. position) within the same provider. Defaults to None. It means client doesn't care users.
            do_render (bool, optional): plot ohlc data with matplotlib or not. Defaults to False.
            enable_trade_log (bool, optional): Store trade log to csv or not. Defaults to False.
            storage (db.PositionStorageBase, optional): Specify supported storage. Defaults to None, then use SQLite.
            log_storage (db.LogStorageBase, optional): Specify supported log storage. Defaults to None, then use CSV.
            risk_option (RiskOption, optional): risk option to use for smart_order when risk_option is not specified in smart_order. Defaults to None.
            data_only (bool, optional): When True, skip account and risk manager initialization. Use this when the client is used only for data download, not for trading. Defaults to False.
        """
        self.auto_index = None
        self._step_index = start_index

        if symbols is None:
            symbols = []
        if not hasattr(self, "_symbols"):
            self._symbols = symbols
        # default config path. Actual Client class can overwrite it if needed.
        self._default_account_config_path = os.path.join(os.path.dirname(__file__), "config/user.yaml")
        self._default_symbol_config_path = os.path.join(os.path.dirname(__file__), "config/oanda_standard.yaml")
        self._default_risk_config = None
        self.do_render = do_render
        self.__closed_position_with_exist = {}
        self._open_orders = {}
        self.frame = frame
        self.user_name = user_name
        self.observation_length = observation_length
        self.enable_trade_log = enable_trade_log
        if self.do_render:
            self.__rendere = graph.Rendere()
            self.__ohlc_index = -1
            self.__is_graph_initialized = False
        if ohlc_columns is None:
            self.ohlc_columns = None
        else:
            ohlc_dict = {}
            for col in ohlc_columns:
                if col.lower() == "open":
                    ohlc_dict["Open"] = col
                elif col.lower() == "high":
                    ohlc_dict["High"] = col
                elif col.lower() == "low":
                    ohlc_dict["Low"] = col
                elif col.lower() == "close":
                    ohlc_dict["Close"] = col
                elif col.lower() == "volume":
                    ohlc_dict["Volume"] = col
                else:
                    ohlc_dict[col] = col
            self.ohlc_columns = ohlc_dict

        if data_only:
            self.account = None
            self.risk_option = None
            self.risk_manager = None
        else:
            if storage is None:
                db_path = os.path.join(os.getcwd(), "finance_client.db")
                storage = db.PositionSQLiteStorage(db_path, provider, user_name)
            self.account = account.Manager(
                account_risk_config=self._default_account_config_path if account_risk_config is None else account_risk_config,
                free_margin=free_margin,
                used_margin=used_margin,
                position_storage=storage,
                log_storage=log_storage,
                provider=provider,
            )
            self.risk_option = risk_option
            self.risk_manager = RiskManager(
                self.account,
                self._default_symbol_config_path if symbol_risk_config is None else symbol_risk_config
            )
        # update max_daily_loss when date is changed. This is used to consider max daily loss limit in risk management.
        self.__last_date = None

        if idc_process is None:
            self.idc_process = []
        else:
            self.idc_process = idc_process
        if pre_process is None:
            self.pre_process = []
        else:
            self.pre_process = pre_process
        # Note: Economic indicater implementation is in progress
        if economic_keys is None:
            self.eco_keys = []
        else:
            self.eco_keys = economic_keys

        self._indices = None

    def reset_state(self):
        """Clear all stored positions and trade logs for this client's account scope.

        Call before starting a new run when resuming after a long pause, so
        stale positions/orders from a previous run are not treated as current.
        No-op when the client was constructed with data_only=True.
        """
        if self.account is not None:
            self.account.reset()

    def _get_quote_to_account_rate(self, symbol: str) -> float:
        """Return the conversion rate from `symbol`'s quote currency into the
        account's base currency (e.g. ~153 for a JPY account trading a
        USD-quoted pair like EURUSD -- 1 USD of stop-loss/profit distance is
        worth ~153 JPY). Returns 1.0 when they already match -- the common
        case (USDJPY/EURJPY on a JPY account) -- which preserves prior
        behavior exactly.

        Assumes a standard 6-character FX symbol (BASEQUOTE, 3 chars each).
        Falls back to 1.0 (with an error logged) if the account's base
        currency is unknown or no live conversion pair can be found: silently
        mis-costing risk is the exact bug this method exists to fix, so a
        fallback here means risk sizing has reverted to that unconverted
        (dangerous for non-account-currency pairs) behavior for this trade --
        treat a logged fallback as this symbol needing attention, not as safe.
        """
        risk_config = self.account.risk_config if self.account is not None else None
        account_currency = risk_config.base_currency if risk_config is not None else None
        if not account_currency or len(symbol) < 6:
            return 1.0

        quote_currency = symbol[3:6]
        if quote_currency == account_currency:
            return 1.0

        direct = f"{quote_currency}{account_currency}"
        try:
            rate = self.get_current_ask(direct)
            if rate:
                return float(rate)
        except Exception:
            logger.debug(f"No direct rate for {direct}; trying inverse {account_currency}{quote_currency}.")

        inverse = f"{account_currency}{quote_currency}"
        try:
            rate = self.get_current_ask(inverse)
            if rate:
                return 1.0 / float(rate)
        except Exception:
            pass

        logger.error(
            f"Could not determine {quote_currency}->{account_currency} conversion rate for {symbol}; "
            f"falling back to 1.0, which mis-sizes risk for any pair not quoted in {account_currency}."
        )
        return 1.0

    def open_trade(
        self,
        is_buy: bool,
        symbol: str,
        volume: float = None,
        price: float = None,
        tp: float = None,
        sl: float = None,
        order_type: int = 0,
        risk_option: RiskOption = None,
        *args,
        **kwargs,
    ):
        """open or order a position

        Args:
            is_buy (bool): buy order or not
            symbol (str): symbol of currency, stock etc. ex USDJPY.
            volume (float, optional): volume of trade unit. If None and risk_option is set, volume is calculated automatically.
            price (float): order price. If None is specified, use market price to order.
            order_type (int): 0: Market, 1: Limit, 2: Stop
            tp (float, optional): specify take profit price. Default is None
            sl (float, optional): specify stop loss price. Default is None
            ohlc_df (pd.DataFrame, optional): Recent OHLC data forwarded to risk_option.calculate()
                so indicators can be computed inside the risk option.
            risk_option (RiskOption, optional): risk option to use for this trade only. Falls back to self.risk_option if None.

        Returns:
            Success (bool): True if order is completed
            Position (Position): position or id which is required to close the position
        """
        kwargs.pop("ohlc_df", None)
        expiration = kwargs.pop("expiration", None)
        if volume is None:
            if self.risk_option is None and risk_option is None:
                raise ValueError("volume must be specified or set risk_option at client init.")
            effective_risk_option = risk_option if risk_option is not None else self.risk_option
            if isinstance(effective_risk_option, RiskOption):
                entry = price if price is not None else (self.get_current_ask(symbol) if is_buy else self.get_current_bid(symbol))
                required_length = effective_risk_option.get_required_ohlc_length()
                if required_length > 0:
                    ohlc_df = self.get_ohlc(symbol, length=required_length, disable_step=True)
                else:
                    ohlc_df = None
                risk_result = self.risk_manager.evaluate_risk(
                    risk_option=effective_risk_option,
                    account_equity=self.get_equity(),
                    symbol=symbol,
                    is_buy=is_buy,
                    entry_price=entry,
                    stop_loss=sl,
                    take_profit=tp,
                    ohlc_df=ohlc_df,
                    quote_to_account_rate=self._get_quote_to_account_rate(symbol),
                )
                volume = risk_result.volume
                if sl is None:
                    sl = risk_result.stop_loss_price
                if tp is None:
                    tp = risk_result.take_profit_price
            else:
                raise ValueError("risk_option must be an instance of RiskOption.")

        if order_type == ORDER_TYPE.market or order_type == ORDER_TYPE.market.value:
            logger.debug("order is requested.")
            symbol_risk_config = self.risk_manager.get_symbol_config(symbol)
            trade_unit = symbol_risk_config.contract_size if symbol_risk_config else 1.0
            leverage = symbol_risk_config.leverage if symbol_risk_config else 1.0
            if self.do_render and self.__ohlc_index == -1:
                # self.__ohlc_index is initialized when get_ohlc is called. If ohlc_index == -1, it means position is opened before get_ohlc.
                try:
                    self.get_ohlc(symbol, length=1, disable_step=True)
                except Exception:
                    # ignore exception as it doesn't relete with the trade
                    logger.exception(f"failed to get ohlc for {symbol}")
                    pass
            if is_buy:
                if price is None:
                    ask_rate = self.get_current_ask(symbol)
                else:
                    ask_rate = price
                logger.debug(f"order price: {ask_rate}")
                suc, result = self._market_buy(symbol=symbol, price=ask_rate, volume=volume, tp=tp, sl=sl, *args, **kwargs)
                if suc:
                    logger.info(f"open long position: {ask_rate}")
                    return True, self.__open_long_position(
                        symbol=symbol,
                        bought_rate=ask_rate,
                        volume=volume,
                        tp=tp,
                        sl=sl,
                        result=result,
                        trade_unit=trade_unit,
                        leverage=leverage,
                        *args,
                        **kwargs,
                    )
                else:
                    logger.error(f"Order is failed as {result}")
                    return False, result
            else:
                if price is None:
                    bid_rate = self.get_current_bid(symbol)
                else:
                    bid_rate = price
                logger.debug(f"order price: {bid_rate}")
                suc, result = self._market_sell(symbol=symbol, price=bid_rate, volume=volume, tp=tp, sl=sl, *args, **kwargs)
                if suc:
                    logger.info(f"open short position: {bid_rate}")
                    return True, self.__open_short_position(
                        symbol=symbol,
                        sold_rate=bid_rate,
                        volume=volume,
                        tp=tp,
                        sl=sl,
                        result=result,
                        trade_unit=trade_unit,
                        leverage=leverage,
                        *args,
                        **kwargs,
                    )
                else:
                    logger.error(f"Order is failed as {result}")
                    return False, result
        else:
            logger.debug("limit/stop order is requested.")
            if price is None:
                logger.error("price must be specified for limit/stop order.")
                return False, None
            symbol_risk_config = self.risk_manager.get_symbol_config(symbol)
            trade_unit = symbol_risk_config.contract_size if symbol_risk_config else 1.0
            leverage = symbol_risk_config.leverage if symbol_risk_config else 1.0
            p = Position(
                POSITION_SIDE.long if is_buy is True else POSITION_SIDE.short,
                price=price,
                symbol=symbol,
                volume=volume,
                tp=tp,
                sl=sl,
                trade_unit=trade_unit,
                leverage=leverage,
            )
            # number to match position and order
            magic_number = uuid.uuid4().int & (1 << 64) - 1
            if order_type == ORDER_TYPE.limit or order_type == ORDER_TYPE.limit.value:
                logger.debug(f"limit order: is_buy {is_buy}")
                if is_buy:
                    suc, ticket_id = self._buy_limit(
                        symbol=symbol, price=price, volume=volume, tp=tp, sl=sl, order_number=magic_number, *args, **kwargs
                    )
                else:
                    suc, ticket_id = self._sell_limit(
                        symbol=symbol, price=price, volume=volume, tp=tp, sl=sl, order_number=magic_number, *args, **kwargs
                    )
                if suc:
                    ticket_id = str(ticket_id)
                    p.id = ticket_id
                    # TODO: persist orders
                    self._open_orders[ticket_id] = Order(
                        ORDER_TYPE.limit,
                        POSITION_SIDE.long if is_buy else POSITION_SIDE.short,
                        symbol,
                        price,
                        volume,
                        trade_unit=trade_unit,
                        leverage=leverage,
                        tp=tp,
                        sl=sl,
                        id=ticket_id,
                        magic_number=magic_number,
                        expiration=expiration,
                    )
                    return suc, p
                else:
                    return suc, ticket_id
            elif order_type == ORDER_TYPE.stop or order_type == ORDER_TYPE.stop.value:
                logger.debug(f"stop order: is_buy {is_buy}")
                if is_buy:
                    suc, ticket_id = self._buy_stop(
                        symbol=symbol, price=price, volume=volume, tp=tp, sl=sl, order_number=magic_number, *args, **kwargs
                    )
                else:
                    suc, ticket_id = self._sell_stop(
                        symbol=symbol, price=price, volume=volume, tp=tp, sl=sl, order_number=magic_number, *args, **kwargs
                    )
                if suc:
                    ticket_id = str(ticket_id)
                    self._open_orders[ticket_id] = Order(
                        ORDER_TYPE.stop,
                        POSITION_SIDE.long if is_buy else POSITION_SIDE.short,
                        symbol,
                        price,
                        volume,
                        trade_unit=trade_unit,
                        leverage=leverage,
                        tp=tp,
                        sl=sl,
                        id=ticket_id,
                        magic_number=magic_number,
                        expiration=expiration,
                    )
                    p.id = ticket_id
                    return suc, p
                else:
                    # this case, ticket_id is message
                    return suc, ticket_id
            else:
                logger.error(f"{order_type} is not defined/implemented.")
                return False, None

    def order(
        self,
        is_buy: bool,
        volume: float,
        symbol: str,
        price: float = None,
        tp: float = None,
        sl: float = None,
        order_type: int = 0,
        *args,
        **kwargs,
    ):
        """alias of open_trade. open_trade is more intuitive name for trading, but order is more common name for trading/order.

        Args:
            is_buy (bool): buy order or not
            volume (float): volume of trade unit
            symbol (str): symbol of currency, stock etc. ex USDJPY.
            price (float): order price. If None is specified, use market price to order.
            order_type (int): 0: Market, 1: Limit, 2: Stop
            tp (float, optional): specify take profit price. Default is None
            sl (float, optional): specify stop loss price. Default is None
        Returns:
            Success (bool): True if order is completed
            Position (Position): position or id which is required to close the position
        """
        return self.open_trade(
            is_buy=is_buy,
            volume=volume,
            symbol=symbol,
            price=price,
            tp=tp,
            sl=sl,
            order_type=order_type,
            *args,
            **kwargs,
        )

    def smart_order(
        self,
        is_buy: bool,
        symbol: str,
        risk_option: RiskOption = None,
        entry_price: float = None,
        tp: float = None,
        sl: float = None,
        order_type: int = 0,
        ohlc_df=None,
        expiration=None,
    ):
        """open or order a position with risk management. volume is calculated by risk_option.

        Args:
            is_buy (bool): buy order or not
            symbol (str): symbol of currency, stock etc. ex USDJPY.
            risk_option (RiskOption, optional): risk option to use for this trade only. Falls back to self.risk_option if None.
            entry_price (float): order price. If None is specified, use market price to order.
            order_type (int): 0: Market, 1: Limit, 2: Stop
            tp (float, optional): specify take profit price. Default is None
            sl (float, optional): specify stop loss price. Default is None
            ohlc_df (pd.DataFrame, optional): Recent OHLC data forwarded to risk_option.calculate()
                so indicators can be computed inside the risk option.
            expiration (datetime | float | None): order expiration. A datetime is used as-is;
                a float is treated as hours from now. None means GTC (no expiry). Only applies
                to limit/stop orders.
        Returns:
            Success (bool): True if order is completed
            Position (Position): position or id which is required to close the position
        """
        effective_risk_option = risk_option if risk_option is not None else self.risk_option
        if effective_risk_option is None:
            raise ValueError("risk_option must be provided or set at client initialization to use smart_order.")
        original = self.risk_option
        self.risk_option = effective_risk_option
        try:
            return self.open_trade(is_buy=is_buy, volume=None, symbol=symbol, price=entry_price, tp=tp, sl=sl, order_type=order_type, ohlc_df=ohlc_df, expiration=expiration)
        finally:
            self.risk_option = original

    def _trading_log(self, position: Position, price, volume, is_open):
        pass

    def close_position(self, position: Position = None, id=None, volume=None, symbol=None, position_side=None, price: float = None):
        """close open_position. If specified volume is less then position, close the specified volume only
        Either position or id must be specified.

        Args:
            position (Position, optional): Position returned by open_trade. Defaults to None.
            id (uuid, optional): Position.id. Ignored if position is specified. Defaults to None.
            volume (float, optional): volume of close position. use all if None. Defaults to None.
            symbols (str, optional): key of symbol
            position_side (str, optional): 1: long, -1: short. if both symbol and position_side is specified, try to order
            price (float, optional): price to close the position. If None is specified, use market price to close.  Defaults to None.
        """
        default_closed_result = ClosedResult()
        default_closed_result.error = True
        if position is not None:
            id = position.id

        if id is not None:
            if id in self.__closed_position_with_exist:
                # message should be added by limit handler
                closed_result = self.__closed_position_with_exist.pop(id)
                logger.info("Specified position was already closed.")
                # mark as error since it is already closed
                closed_result.error = True
                return closed_result
            if position is None:
                position = self.account.storage.get_position(id)
            if volume is None or volume == 0:
                if position is not None:
                    volume = position.volume
                else:
                    logger.error(f"both volume and position is None: {id}")
                    default_closed_result.msg = "both volume and position is None"
                    return default_closed_result
            if symbol is None:
                if position is None:
                    logger.error(f"position is None for id: {id}")
                    default_closed_result.msg = "position is None"
                    return default_closed_result
                symbol = position.symbol
            if position.result is None:
                position.result = position.id
        else:
            if symbol is None or position_side is None:
                error_msg = "Either id or symbol and position_side should be specified."
                logger.error(error_msg)
                default_closed_result.msg = error_msg
                return default_closed_result
            if volume is None:
                volume = 1
            symbol_risk_config = self.risk_manager.get_symbol_config(symbol)
            trade_unit = symbol_risk_config.contract_size if symbol_risk_config else 1
            leverage = symbol_risk_config.leverage if symbol_risk_config else 1.0
            position = Position(
                position_side=position_side,
                symbol=symbol,
                price=price,
                volume=volume,
                trade_unit=trade_unit,
                leverage=leverage,
                tp=None,
                sl=None,
                option=None,
                result=None,
                time_index=self.get_current_datetime(),
                id=None,
            )

        position_plot = 0
        if position.position_side == POSITION_SIDE.long:
            logger.debug(f"close long position is ordered for {id}")
            if price is None:
                price = self.get_current_bid(position.symbol)
                logger.debug(f"order close with current ask rate {price}")
            logger.debug(f"close long position is ordered for {position}")
            result = self._sell_to_close(position.symbol, price, volume, option_info=position.option, result=position.result)
            if result is False or isinstance(result, OrderStateUnknown):
                default_closed_result.msg = result if isinstance(result, OrderStateUnknown) else "Failed to close position"
                return default_closed_result
            position_plot = -2
        elif position.position_side == POSITION_SIDE.short:
            logger.debug(f"close short position is ordered for {id}")
            if price is None:
                price = self.get_current_ask(position.symbol)
                logger.debug(f"order close with current bid rate {price}")
            logger.debug(f"close short position is ordered for {position}")
            result = self._buy_to_close(position.symbol, price, volume, option_info=position.option, result=position.result)
            if result is False or isinstance(result, OrderStateUnknown):
                default_closed_result.msg = result if isinstance(result, OrderStateUnknown) else "Failed to close position"
                return default_closed_result
            position_plot = -1
        else:
            logger.warning(f"Unkown position_side {position.position_side} is specified on close_position.")
        if self.do_render:
            self.__rendere.add_trade_history_to_latest_tick(position_plot, price, self.__ohlc_index)
        closed_result = self.account.close_position(position.id, price, volume=volume, position=position, index=self.get_current_datetime())
        return closed_result

    def close_all_positions(self, symbols: list = None):
        """close all open_position with market price
        if None is pecified for symbols, close all positions regardless of symbol
        """

        if symbols is None:
            symbols = []
        if isinstance(symbols, str):
            symbols = [symbols]

        both_positions = self.account.storage.get_positions(symbols=symbols)
        results = []
        for positions in both_positions:
            for position in positions:
                result = self.close_position(position=position)
                results.append(result)
        pending_results = self.__closed_position_with_exist.copy()
        for id, result in pending_results.items():
            result.error = True
            results.append(result)
            self.__closed_position_with_exist.pop(id)
        return results

    def close_long_positions(self, symbols: list = None):
        """close all open_long_position.
        sell_for_settlement is calleds for each position
        """
        if isinstance(symbols, str):
            symbols = [symbols]
        positions = self.account.storage.get_long_positions(symbols=symbols)
        results = []
        num_positions = len(positions)
        if num_positions == 0:
            logger.info("no long positions to close.")
            return results
        for position in positions:
            result = self.close_position(position=position)
            results.append(result)
        num_results = len(results)
        if num_positions != num_results:
            logger.warning(f"number of closed results {num_results} is different from number of positions {num_positions}")
        return results

    def close_short_positions(self, symbols: list = None):
        """close all open_long_position.
        sell_for_settlement is calleds for each position
        """
        if isinstance(symbols, str):
            symbols = [symbols]
        positions = self.account.storage.get_short_positions(symbols=symbols)
        results = []
        num_positions = len(positions)
        if num_positions == 0:
            logger.info("no short positions to close.")
            return results
        for position in positions:
            result = self.close_position(position=position)
            results.append(result)
        num_results = len(results)
        return results

    def get_daily_realized_pnl(self, date: str = None) -> float:
        """get daily realized pnl for the date. This is used to consider max daily loss limit in risk management.

        Args:
            date (str): date in format "YYYY-MM-DD". If None is specified, get today's daily realized pnl.

        Returns:
            float: daily realized pnl
        """
        return self.account.get_daily_realized_pnl(date)

    def get_position(self, id) -> Union[Position, None]:
        """get position by id

        Args:
            id (uuid): position id

        Returns:
            Position or None: position if found
        """
        position = self.account.storage.get_position(id)
        return position

    def get_positions(self, symbols=None) -> List[Position]:
        """get all positions
        Args:
            symbols (list, optional): list of symbols to filter positions. Defaults to None.
        Returns:
            list: list of Position
        """
        long_positions, short_positions = self.account.get_positions(symbols=symbols)
        long_positions.extend(short_positions)
        return long_positions

    def update_position(self, position: Union[int, Position], tp: float = None, sl: float = None):
        """update position's take profit and stop loss

        Args:
            position (Union[int, Position]): position id or Position object
            tp (float, optional): take profit price. Defaults to None.
            sl (float, optional): stop loss price. Defaults to None.

        Returns:
            bool: True if update is successful
        """
        if isinstance(position, int) or isinstance(position, str):
            position = self.account.storage.get_position(position)
            if position is None:
                logger.error(f"position {position} is not found.")
                return False
        suc = self.account.update_position(position, tp=tp, sl=sl)
        return suc

    def get_unit_size(self, symbol: str) -> float:
        return 1.0

    def update_risk_config(self, account_risk_config: AccountRiskConfig = None, symbol_risk_config: dict[str, SymbolRiskConfig] = None):
        """update risk config

        Args:
            account_risk_config (AccountRiskConfig, optional): risk config to calculate volume in smart order. Defaults to None.
            symbol_risk_config (dict[str, SymbolRiskConfig], optional): risk config for each symbol. Defaults to None.
        """
        if account_risk_config is not None:
            self.account.risk_config = account_risk_config
        if symbol_risk_config is not None:
            self.risk_manager.symbol_risk_config = symbol_risk_config

    def _sync_positions(self, actual_positions):
        long_positions, short_positions = self.account.storage.get_positions()
        all_our_positions = {}
        for position in long_positions:
            all_our_positions[str(position.id)] = position
        for position in short_positions:
            all_our_positions[str(position.id)] = position

        # remove unhandled positions
        for id, position in all_our_positions.items():
            is_found = False
            for actual_position in actual_positions:
                if str(id) == str(actual_position.id):
                    is_found = True
                    break
            if not is_found:
                logger.debug(f"position {repr(id)} is not found in actual positions. remove it from our positions.")
                self.account.storage.delete_position(id)

        # add missing positions
        for actual_position in actual_positions:
            if str(actual_position.id) not in all_our_positions:
                logger.debug(f"position {repr(actual_position.id)} is not found in our positions. add it to our positions.")
                self.account.storage.store_position(actual_position)

    def _get_required_length(self, processes: list) -> int:
        required_length_list = [0]
        for process in processes:
            required_length_list.append(process.get_minimum_required_length())
        return max(required_length_list)

    def run_processes(self, data: pd.DataFrame, symbols: list = [], idc_processes=[], pre_processes=[], grouped_by_symbol=False) -> pd.DataFrame:
        """
        Ex. you can define and provide MACD as process. The results of the process are stored as dataframe[key] = values
        """
        data_cp = data.copy()

        if idc_processes is not None:
            for process in idc_processes:
                data_cp = process(data_cp, symbols, grouped_by_symbol)

        if pre_processes is not None:
            for process in pre_processes:
                data_cp = process(data_cp, symbols, grouped_by_symbol)
        return data_cp

    def get_economic_idc(self, keys, start, end):
        data = []
        for key in keys:
            idc_data = fprocess.get_indicater(key, start, end)
            if idc_data is not None:
                data.append(idc_data)
        if len(data) > 0:
            return pd.concat(data, axis=1)
        return pd.DataFrame()

    def get_client_params(self):
        common_args = {"budget": self.account.budget, "frame": self.frame, "provider": self.account.provider}
        add_params = self.get_additional_params()
        common_args.update(add_params)
        return common_args

    # override if actual client can check if position is closed by tp/sl
    def _check_position(self, position: Position, **kwargs):
        logger.debug(f"check position: {position.id}")
        low_price = kwargs.get("low_price")
        high_price = kwargs.get("high_price")

        closed_price = None
        # start checking stop loss at first.
        if position.sl is not None:
            logger.debug(f"sl: {position.sl}, high: {high_price}, low: {low_price}")
            if position.position_side == POSITION_SIDE.long:
                if position.sl >= low_price:
                    closed_price = position.sl
            elif position.position_side == POSITION_SIDE.short:
                if position.sl <= high_price:
                    closed_price = position.sl
            else:
                logger.error(f"unkown position_side: {position.position_side}")

        if position.tp is not None:
            logger.debug(f"tp: {position.tp}, high: {high_price}, low: {low_price}")
            if position.position_side == POSITION_SIDE.long:
                if position.tp <= high_price:
                    closed_price = position.tp
            elif position.position_side == POSITION_SIDE.short:
                if position.tp >= low_price:
                    closed_price = position.tp
            else:
                logger.error(f"unkown position_side: {position.position_side}")
        return closed_price

    def __check_pending_positions_completion(self, ohlc_df: pd.DataFrame, symbols: list):
        if len(self.account.listening_positions) > 0:
            # handle take profit and stop loss
            positions = self.account.listening_positions.copy()
            logger.debug("start checking the tp and sl of positions")
            if self.ohlc_columns is None:
                self.ohlc_columns = self.get_ohlc_columns()
            high_column = self.ohlc_columns["High"]
            low_column = self.ohlc_columns["Low"]
            # assume trading data is retrieved every frame
            if ohlc_df.empty:
                return
            tick = ohlc_df.iloc[-1]
            for id, position in positions.items():
                closed_price = self._check_position(position, low_price=tick[low_column], high_price=tick[high_column])
                if closed_price is not None:
                    result = self.account.close_position(
                        id=position.id,
                        price=closed_price,
                        volume=position.volume,
                        position=position,
                        index=self.get_current_datetime(),
                    )
                    if result is not None:
                        # save the result to decline close order to the position
                        # TODO: use history data instead of dict
                        result.msg = "Position is closed by tp/sl"
                        self.__closed_position_with_exist[position.id] = result
                        logger.info(f"Position is closed by limit: {result}")
                        if self.do_render:
                            if position.position_side == POSITION_SIDE.long:
                                self.__rendere.add_trade_history_to_latest_tick(-2, position.sl, self.__ohlc_index)
                            else:
                                self.__rendere.add_trade_history_to_latest_tick(-1, position.sl, self.__ohlc_index)
                    self.account.remove_position_from_listening(position.id)
        if len(self._open_orders) > 0:
            # handle limit and stop orders
            orders = self._open_orders.copy()
            logger.debug("start checking the completion of open orders")
            closed_orders = []
            try:
                tick = ohlc_df.iloc[-1]
            except Exception as e:
                logger.error(f"Failed to get the latest tick data: {e}")
                return
            for id, order in orders.items():
                logger.debug(f"checking order: {id}")
                if order.expiration is not None:
                    now = datetime.datetime.now(tz=datetime.timezone.utc)
                    if now >= order.expiration:
                        logger.info(f"order {id} expired at {order.expiration}, cancelling")
                        closed_orders.append(id)
                        continue
                if order.order_type == ORDER_TYPE.limit or order.order_type == ORDER_TYPE.stop:
                    self.ohlc_columns = self.get_ohlc_columns()
                    high_column = self.ohlc_columns["High"]
                    low_column = self.ohlc_columns["Low"]
                    open_price = None
                    # logger.debug(f"tick: {tick}, order_price: {order.price}, order_type: {order.order_type}, position_side: {order.position_side}")
                    if order.order_type == ORDER_TYPE.limit:
                        if order.position_side == POSITION_SIDE.long:
                            if tick[low_column] <= order.price:
                                open_price = order.price
                        elif order.position_side == POSITION_SIDE.short:
                            if tick[high_column] >= order.price:
                                open_price = order.price
                    elif order.order_type == ORDER_TYPE.stop:
                        if order.position_side == POSITION_SIDE.long:
                            if tick[high_column] >= order.price:
                                open_price = order.price
                        elif order.position_side == POSITION_SIDE.short:
                            if tick[low_column] <= order.price:
                                open_price = order.price
                    if open_price is not None:
                        if order.position_side == POSITION_SIDE.long:
                            logger.info(f"long position is opened by limit/stop order: {open_price}")
                            if self.__open_long_position(
                                symbol=order.symbol,
                                bought_rate=open_price,
                                volume=order.volume,
                                trade_unit=order.trade_unit,
                                leverage=order.leverage,
                                tp=order.tp,
                                sl=order.sl,
                                result=None,
                            ):
                                closed_orders.append(id)
                        else:
                            logger.info(f"short position is opened by limit/stop order: {open_price}")
                            if self.__open_short_position(
                                symbol=order.symbol, sold_rate=open_price, volume=order.volume, trade_unit=order.trade_unit, leverage=order.leverage,
                                tp=order.tp, sl=order.sl, result=None
                            ):
                                closed_orders.append(id)
            # remove closed orders
            for id in closed_orders:
                ticket_id = str(id)
                if ticket_id in self._open_orders:
                    self._open_orders.pop(ticket_id)
                    logger.debug(f"order {ticket_id} is removed from open orders as it is closed by limit/stop order.")

    def __plot_data(self, symbols: list, data_df: pd.DataFrame):
        if self.__is_graph_initialized is False:
            ohlc_columns = self.get_ohlc_columns(symbols)
            args_dict = {"ohlc_columns": (ohlc_columns["Open"], ohlc_columns["High"], ohlc_columns["Low"], ohlc_columns["Close"])}
            result = self.__rendere.register_ohlc(symbols, data_df, **args_dict)
            self.__ohlc_index = result
            self.__is_graph_initialized = True
        else:
            self.__rendere.update_ohlc(data_df, self.__ohlc_index)
        self.__rendere.plot()

    def __plot_data_width_indicaters(self, symbols: list, data_df: pd.DataFrame):
        if self.__is_graph_initialized is False:
            ohlc_columns = self.get_ohlc_columns()
            args_dict = {
                "ohlc_columns": (ohlc_columns["Open"], ohlc_columns["High"], ohlc_columns["Low"], ohlc_columns["Close"]),
                "idc_processes": self.idc_process,
                "index": self.__ohlc_index,
            }
            result = self.__rendere.register_ohlc_with_indicaters(symbols, data_df, **args_dict)
            self.__ohlc_index = result
            self.__is_graph_initialized = True
        else:
            self.__rendere.update_ohlc(data_df, self.__ohlc_index)
        self.__rendere.plot()

    def __get_training_data(
        self,
        length,
        symbols,
        frame,
        columns,
        indices,
        idc_processes,
        pre_processes,
        economic_keys,
        grouped_by_symbol,
        do_run_process,
        do_add_eco_idc,
        data_freq,
    ):
        if length is None:
            length = 1
        chunk_data = []
        for index in indices:
            required_length = 0
            if do_run_process:
                required_length += self._get_required_length(idc_processes + pre_processes)
            if length < required_length:
                target_length = required_length
            else:
                target_length = length
            ohlc_df = self._get_ohlc_from_client(
                length=target_length,
                symbols=symbols,
                frame=frame,
                columns=columns,
                index=index,
                grouped_by_symbol=grouped_by_symbol,
            )

            if do_run_process:
                data = self.run_processes(ohlc_df, symbols, idc_processes, pre_processes, grouped_by_symbol)
            else:
                data = ohlc_df

            if do_add_eco_idc:
                first_index = ohlc_df.index[0]
                end_index = ohlc_df.index[-1]
                indicaters_df = self.get_economic_idc(economic_keys, first_index, end_index)
                indicaters_df = indicaters_df.groupby(pd.Grouper(level=0, freq=data_freq)).first()
                if frame < Frame.D1:
                    if indicaters_df.index.tzinfo is None:
                        indicaters_df.index = pd.to_datetime(indicaters_df.index, utc=True)
                indicaters_df = indicaters_df.ffill()
                data = pd.concat([data, indicaters_df], axis=1)
                data.dropna(thresh=len(data.columns), inplace=True)

            chunk_data.append(data.iloc[-length:].values)
        chunk_data = np.array(chunk_data)
        return chunk_data

    def __get_trading_data(
        self,
        length,
        symbols,
        frame,
        columns,
        index,
        idc_processes,
        pre_processes,
        economic_keys,
        grouped_by_symbol,
        do_run_process,
        do_add_eco_idc,
        data_freq,
    ):
        required_length = 0
        if do_run_process:
            required_length += self._get_required_length(idc_processes + pre_processes)

        if length is None or length == slice(None):
            ohlc_df = self._get_ohlc_from_client(
                length=length, symbols=symbols, frame=frame, columns=columns, index=index, grouped_by_symbol=grouped_by_symbol
            )
        else:
            if length < required_length:
                target_length = required_length
            else:
                target_length = length
            ohlc_df = self._get_ohlc_from_client(
                length=target_length, symbols=symbols, frame=frame, columns=columns, index=index, grouped_by_symbol=grouped_by_symbol
            )

        if isinstance(ohlc_df.index, pd.DatetimeIndex) and data_freq is not None:
            # drop duplicates
            ohlc_df = ohlc_df.groupby(pd.Grouper(level=0, freq=data_freq)).first()
            ohlc_df.dropna(how="all", inplace=True)

        if self.simulates_order_fills:
            t = threading.Thread(target=self.__check_pending_positions_completion, args=(ohlc_df, symbols), daemon=True)
            t.start()

        if do_run_process:
            if isinstance(ohlc_df, pd.DataFrame) and len(ohlc_df) >= required_length:
                data = self.run_processes(ohlc_df, symbols, idc_processes, pre_processes, grouped_by_symbol)
                if self.do_render:
                    self.__plot_data_width_indicaters(symbols, data)
            else:
                logger.error("data length is insufficient to caliculate indicaters.")
                data = ohlc_df
        else:
            data = ohlc_df
            if self.do_render:
                self.__plot_data(symbols, data)

        if do_add_eco_idc:
            first_index = ohlc_df.index[0]
            end_index = ohlc_df.index[-1]
            indicaters_df = self.get_economic_idc(economic_keys, first_index, end_index)
            if isinstance(indicaters_df.index, (pd.DatetimeIndex, pd.TimedeltaIndex, pd.PeriodIndex)) and data_freq is not None:
                indicaters_df = indicaters_df.groupby(pd.Grouper(level=0, freq=data_freq)).first()
                if frame < Frame.D1:
                    if indicaters_df.index.tzinfo is None:
                        indicaters_df.index = pd.to_datetime(indicaters_df.index, utc=True)
                indicaters_df = indicaters_df.ffill()
            data = pd.concat([data, indicaters_df], axis=1)
            data.dropna(how="all", inplace=True)

        if length is None:
            return data
        else:
            return data.iloc[-length:]

    def calculate_margin(self, symbol: str, price: float, volume: float, trade_unit: float = None, leverage: float = None):
        """calculate margin for the trade. This function is used for risk management.

        Args:
            symbol (str): symbol of currency, stock etc. ex USDJPY.
            price (float): price of the trade
            volume (float): volume (volume) of the trade
            position_side (int): 1 for long, -1 for short
        Returns:
            float: margin for the trade
        """
        if trade_unit is None or leverage is None:
            symbol_config = self.symbol_risk_config.get(symbol, None)
            if symbol_config is not None:
                trade_unit = trade_unit if trade_unit is not None else symbol_config.contract_size
                leverage = leverage if leverage is not None else symbol_config.leverage
            else:
                logger.warning(f"trade_unit or leverage is not specified for symbol {symbol}. use default value 1.0 for both.")
                trade_unit = 1.0
                leverage = 1.0
        margin = self.account.calculate_margin(price, volume, trade_unit=trade_unit, leverage=leverage)

        return margin

    def download(self, symbols, length: int = None, frame: int = None, grouped_by_symbol=True, file_path=None):
        """download symbol data with specified length. This function omit processing and return raw data, saving data into data folder.

        Args:
            symbols (list[str]): list of symbols.
            length (int | None): specify data length > 1. If None is specified, return all date.
            frame (int | None): specify frame to get time series data. If None, default value is used instead.
            grouped_by_symbol (bool): if True, return data is grouped by symbol. Defaults to True.
            file_path (str): file path to save data. If None, file is save on default path. Default path is specified by enviornment variables by data_path, it environment variable is not set, data is saved on os.getcwd()/data_source

        Returns:
            pd.DataFrame: ohlc data of symbols which is sorted from older to latest. data are returned with length from latest data
            Column name is depend on actual client. You can get column name dict by get_ohlc_columns function

        """

        if type(symbols) == str:
            symbols = [symbols]
        if len(symbols) == 0:
            raise ValueError("symbols must be specified")
        if frame is None:
            frame = self.frame
        # data save should be handled by each client
        ohlc_df = self._get_ohlc_from_client(length=length, symbols=symbols, frame=frame, columns=None, index=None, grouped_by_symbol=True)
        if file_path is not None:
            ohlc_df.to_csv(file_path, index=True)
            logger.info(f"file is saved on {file_path}")
        else:
            default_path = self._get_default_path()
            if default_path is None:
                logger.info("save is not supported by this client.")
            else:
                # TODO: handle save logic in base class
                logger.info(f"file is saved on {default_path}")
        return ohlc_df

    def get_ohlc(
        self,
        symbols: Union[
            Any,
            str,
            Sequence[Any],
            slice,
            np.ndarray,
            pd.Series,
        ] = None,
        length: int = None,
        frame: int = None,
        columns: list = None,
        index=None,
        idc_processes=None,
        pre_processes=None,
        economic_keys=None,
        grouped_by_symbol=True,
        **kwargs,
    ) -> pd.DataFrame:
        """get ohlc data with specified length

        Args:
            symbols: selector of columns. Typically it passed as df.loc[index, symbols].
            length (int | None): specify data length > 1. If None is specified, return all date.
            frame (int | None): specify frame to get time series data. If None, default value is used instead.
            index (int or list[int]): specify index copy from. If list has multiple indices, return numpy array as (indices_size, column_size, data_length).
            columns: specify columns. If not specified, return open, high, low, close.
              step_index is not change if index is specified even auto_indx is True as typically this option is used for machine learning.
              Defaults None and this case step_index is used.
            idc_processes (Process, optional) : list of indicater process. Dafaults to []
            pre_processes (Process, optional) : list of pre process. Defaults to []

        Returns:
            pd.DataFrame: ohlc data of symbols which is sorted from older to latest. data are returned with length from latest data
            Column name is depend on actual client. You can get column name dict by get_ohlc_columns function
        """
        if symbols is None:
            if self.symbols is None:
                raise ValueError("symbols must be specified")
            symbols = self.symbols
        if length is None:
            if self.observation_length is not None:
                length = self.observation_length
            else:
                length = None

        if frame is None:
            frame = self.frame

        if idc_processes is None:
            if self.idc_process is not None and len(self.idc_process) > 0:
                idc_processes = self.idc_process
            else:
                idc_processes = []
        if pre_processes is None:
            if self.pre_process is not None and len(self.pre_process) > 0:
                pre_processes = self.pre_process
            else:
                pre_processes = []
        if economic_keys is None:
            economic_keys = self.eco_keys
        disable_step = kwargs.get("disable_step", False)
        if disable_step:
            auto_step_index = self.auto_step_index
            self.auto_step_index = False

        do_run_process = False
        if len(idc_processes) > 0 or len(pre_processes) > 0:
            do_run_process = True

        do_add_eco_idc = False
        if len(economic_keys) > 0:
            do_add_eco_idc = True
        if isinstance(frame, str):
            data_freq = frame
            frame = Frame.to_freq(frame)
        else:
            data_freq = Frame.freq_str[frame]

        if index is None or type(index) is int:
            # return DataFrame for trading
            try:
                ohlc_df = self.__get_trading_data(
                    length=length,
                    symbols=symbols,
                    frame=frame,
                    columns=columns,
                    index=index,
                    idc_processes=idc_processes,
                    pre_processes=pre_processes,
                    economic_keys=economic_keys,
                    grouped_by_symbol=grouped_by_symbol,
                    do_run_process=do_run_process,
                    do_add_eco_idc=do_add_eco_idc,
                    data_freq=data_freq,
                )
            except StopIteration as e:
                if disable_step:
                    self.auto_step_index = auto_step_index
                raise e
            except Exception as e:
                logger.error(f"Failed to get trading data: {e}")
                if disable_step:
                    self.auto_step_index = auto_step_index
                return pd.DataFrame()
            try:
                index = ohlc_df.index[0]
                dt = self._index_to_datetime(index)
                if isinstance(dt, datetime.datetime):
                    current_date = dt.date()
                    if self.__last_date is None or current_date > self.__last_date:
                        self.__last_date = current_date
                        self.account.update_daily_max_loss()
                        logger.info(f"date is updated to {self.__last_date}. daily max loss is updated to {self.account.daily_max_loss}")
            except Exception as e:
                logger.error(f"Failed to get datetime from index: {e}")
                dt = None
            finally:
                if disable_step:
                    self.auto_step_index = auto_step_index
            return ohlc_df
        else:
            # training
            try:
                ohlc_df = self.__get_training_data(
                    length=length,
                    symbols=symbols,
                    frame=frame,
                    columns=columns,
                    indices=index,
                    idc_processes=idc_processes,
                    pre_processes=pre_processes,
                    economic_keys=economic_keys,
                    grouped_by_symbol=grouped_by_symbol,
                    do_run_process=do_run_process,
                    do_add_eco_idc=do_add_eco_idc,
                    data_freq=data_freq,
                )
            except Exception as e:
                logger.error(f"Failed to get training data: {e}")
                return pd.DataFrame()
            finally:
                if disable_step:
                    self.auto_step_index = auto_step_index
            return ohlc_df

    # Need to implement in the actual client

    @abstractmethod
    def get_additional_params(self):
        return {}

    @abstractmethod
    def _get_ohlc_from_client(self, length, symbols: list, frame: int, columns: list, index: list, grouped_by_symbol: bool):
        return pd.DataFrame()

    def get_future_rates(self, interval) -> pd.DataFrame:
        pass

    @abstractmethod
    def get_current_ask(self, symbols: list = None) -> pd.Series:
        print("Need to implement get_current_ask on your client")

    @abstractmethod
    def get_current_bid(self, symbols: list = None) -> pd.Series:
        print("Need to implement get_current_bid on your client")

    # Override if provider has datetime index
    def get_current_datetime(self):
        if self.frame is None:
            return datetime.datetime.now(tz=datetime.timezone.utc)
        return Frame.get_frame_time(datetime.datetime.now(tz=datetime.timezone.utc), self.frame)

    def get_params(self) -> dict:
        print("Need to implement get_params")

    def get_next_tick(self, frame=5):
        print("Need to implement get_next_tick")

    def _get_default_path(self):
        return None

    @abstractmethod
    def __len__(self):
        print("Need to implement __len__")

    @property
    def indices(self):
        if self._indices is None:
            required_length = [0]
            for process in self.idc_process:
                required_length.append(process.get_minimum_required_length())
            for process in self.pre_process:
                required_length.append(process.get_minimum_required_length())
            minimum_length = max(required_length)
            if self.observation_length:
                self._indices = [index for index in range(self.observation_length + minimum_length, len(self))]
            else:
                self._indices = [index for index in range(minimum_length, len(self))]
        return self._indices

    @property
    def symbols(self):
        return self.get_symbols()

    # define wallet client
    def _market_buy(self, symbol, price, volume, tp, sl, *args, **kwargs):
        return True, uuid.uuid4().hex

    def _market_sell(self, symbol, price, volume, tp, sl, *args, **kwargs):
        return True, uuid.uuid4().hex

    def _buy_limit(self, symbol, price, volume, tp, sl, order_number, *args, **kwargs):
        return True, uuid.uuid4().hex

    def _sell_limit(self, symbol, price, volume, tp, sl, order_number, *args, **kwargs):
        return True, uuid.uuid4().hex

    def _buy_stop(self, symbol, price, volume, tp, sl, order_number, *args, **kwargs):
        return True, uuid.uuid4().hex

    def _sell_stop(self, symbol, price, volume, tp, sl, order_number, *args, **kwargs):
        return True, uuid.uuid4().hex

    def _buy_to_close(self, symbol, ask_rate, volume, option_info, result):
        return True

    def _sell_to_close(self, symbol, bid_rate, volume, option_info, result):
        return True

    def cancel_order(self, id: str):
        ticket_id = str(id)
        if ticket_id in self._open_orders:
            self._open_orders.pop(ticket_id)
            return True
        return False

    def get_recent_closed_trades(self, hours: float = 24.0) -> list:
        """Recently closed positions of this client (live brokers only).

        Returns:
            list[dict]: see MT5Client.get_recent_closed_trades. Empty by default.
        """
        return []

    def get_orders(self):
        return self._open_orders.values()

    def get_remaining_orders(self):
        return {}

    # defined by the actual client for dataset or env if needed
    def reset(self, mode=None):
        print("Need to implement reset")

    def close_client(self):
        try:
            self.account.storage.close()
        except Exception:
            pass

    @property
    def max(self):
        print("Need to implement max")
        return 1

    @property
    def min(self):
        print("Need to implement min")
        return -1

    def __get_long_position_diffs(self, standalization="minimax"):
        positions = self.account.storage.get_long_positions()
        if len(positions) > 0:
            diffs = []
            if standalization == "minimax":
                for key, position in positions.items():
                    current_bid = self.get_current_bid(position.symbol)
                    current_bid = fprocess.standalization.mini_max(current_bid, self.min, self.max, (0, 1))
                    price = fprocess.standalization.mini_max(position.price, self.min, self.max, (0, 1))
                    diffs.append(current_bid - price)
            else:
                for key, position in positions.items():
                    current_bid = self.get_current_bid(position.symbol)
                    diffs.append(current_bid - position.price)
            return diffs
        else:
            return []

    def __get_short_position_diffs(self, standalization="minimax"):
        positions = self.account.storage.get_short_positions()
        if len(positions) > 0:
            diffs = []
            if standalization == "minimax":
                for key, position in positions.items():
                    current_ask = self.get_current_ask(position.symbol)
                    current_ask = fprocess.standalization.mini_max(current_ask, self.min, self.max, (0, 1))

                    price = fprocess.standalization.mini_max(position.price, self.min, self.max, (0, 1))
                    diffs.append(price - current_ask)
            else:
                for key, position in positions.items():
                    current_ask = self.get_current_ask(position.symbol)
                    diffs.append(position.price - current_ask)
            return diffs
        else:
            return []

    def get_diffs(self, position_side=None) -> list:
        if position_side == POSITION_SIDE.long:
            return self.__get_long_position_diffs()
        elif position_side == POSITION_SIDE.short:
            return self.__get_short_position_diffs()
        else:
            diffs = self.__get_long_position_diffs()
            bid_diffs = self.__get_short_position_diffs()
            if len(bid_diffs) > 0:
                diffs.append(*bid_diffs)
            return diffs

    def get_diffs_with_minmax(self, position_side=None) -> list:
        if position_side == POSITION_SIDE.long:
            return self.__get_long_position_diffs(standalization="minimax")
        elif position_side == POSITION_SIDE.short:
            return self.__get_short_position_diffs(standalization="minimax")
        else:
            diffs = self.__get_long_position_diffs(standalization="minimax")
            bid_diffs = self.__get_short_position_diffs(standalization="minimax")
            if len(bid_diffs) > 0:
                diffs.append(*bid_diffs)
            return diffs

    def __open_long_position(self, symbol, bought_rate, volume, trade_unit, leverage=1.0, tp=None, sl=None, option_info=None, result=None):
        logger.debug(f"open long position is created: {symbol}, {bought_rate}, {volume}, {tp}, {sl}, {option_info}, {result}")
        p = self.account.open_position(
            position_side=POSITION_SIDE.long,
            symbol=symbol,
            price=bought_rate,
            volume=volume,
            trade_unit=trade_unit,
            leverage=leverage,
            tp=tp,
            sl=sl,
            index=self.get_current_datetime(),
            option=option_info,
            result=result,
        )
        if p is not None:
            if self.do_render:
                self.__rendere.add_trade_history_to_latest_tick(1, bought_rate, self.__ohlc_index)
            if self.enable_trade_log:
                self._trading_log(p.id, bought_rate, volume, True)
        return p

    def __open_short_position(self, symbol, sold_rate, volume, trade_unit, leverage=1.0, tp=None, sl=None, option_info=None, result=None):
        logger.debug(f"open short position is created: {symbol}, {sold_rate}, {volume}, {tp}, {sl}, {option_info}, {result}")
        p = self.account.open_position(
            position_side=POSITION_SIDE.short,
            symbol=symbol,
            price=sold_rate,
            volume=volume,
            trade_unit=trade_unit,
            leverage=leverage,
            tp=tp,
            sl=sl,
            index=self.get_current_datetime(),
            option=option_info,
            result=result,
        )
        if p is not None:
            if self.do_render:
                self.__rendere.add_trade_history_to_latest_tick(2, sold_rate, self.__ohlc_index)
            if self.enable_trade_log:
                self._trading_log(p.id, sold_rate, volume, True)
        return p

    def _get_columns_from_data(self, symbol=slice(None)):
        # disable auto index and rendering option
        temp = self.auto_index
        self.auto_index = False
        temp_r = self.do_render
        self.do_render = False
        data = self.get_ohlc(symbol, 1, disable_step=True)
        # revert options
        self.auto_index = temp
        self.do_render = temp_r

        return data.columns

    def _index_to_datetime(self, index):
        if isinstance(index, pd.Timestamp):
            return index.to_pydatetime()
        elif isinstance(index, pd.DatetimeIndex):
            return index.to_pydatetime()
        elif isinstance(index, datetime.datetime):
            return index
        elif isinstance(index, int) or isinstance(index, float):
            try:
                date = datetime.datetime.fromtimestamp(index)
                return date
            except Exception as e:
                logger.error(f"Failed to convert index to datetime: {index}")
                raise e
        else:
            date_str = str(index)
            try:
                date = datetime.datetime.fromisoformat(date_str)
                return date
            except ValueError:
                logger.error(f"Failed to convert index to datetime: {index}")
            try:
                date = datetime.datetime.fromtimestamp(date_str)
                return date
            except Exception as e:
                logger.error(f"Failed to convert index to datetime: {index}")
                raise e

    def get_ohlc_columns(self, symbol: str = slice(None), out_type="dict", ignore=None) -> dict:
        """returns column names of ohlc data.

        Returns:
            dict: format is {"Open": ${open_column}, "High": ${high_column}, "Low": ${low_column}, "Close": ${close_column}, "Time": ${time_column} (Optional), "Volume": ${volume_column} (Optional)}
        """
        if self.ohlc_columns is None:
            self.ohlc_columns = {}
            is_no_symbol = symbol == slice(None) or (isinstance(symbol, list) and len(symbol) == 0)
            columns = self._get_columns_from_data(symbol)
            if type(columns) == pd.MultiIndex:
                if is_no_symbol:
                    if fprocess.ohlc.is_grouped_by_symbol(columns):
                        columns = set(columns.droplevel(0))
                    else:
                        columns = set(columns.droplevel(1))
                else:
                    if symbol in columns.droplevel(0):
                        # grouped_by_symbol = False
                        columns = columns.swaplevel(0, 1)
                    elif symbol not in columns.droplevel(1):
                        raise ValueError(f"Specified symbol {symbol} not found on columns.")
                    try:
                        columns = columns[columns.get_level_values(0) == symbol].get_level_values(1).unique()
                    except Exception as e:
                        logger.exception(f"Failed to get columns for symbol {symbol}")
                        raise e
            for column in columns:
                column_ = str(column).lower()
                if column_ == "open":
                    self.ohlc_columns["Open"] = column
                elif column_ == "high":
                    self.ohlc_columns["High"] = column
                elif column_ == "low":
                    self.ohlc_columns["Low"] = column
                elif "close" in column_:
                    self.ohlc_columns["Close"] = column
                elif "time" in column_:  # assume time, timestamp or datetime
                    self.ohlc_columns["Time"] = column
                elif "volume" in column_:
                    self.ohlc_columns["Volume"] = column
                elif "spread" in column_:
                    self.ohlc_columns["Spread"] = column

        ohlc_columns = self.ohlc_columns.copy()
        if ignore is not None:
            if type(ignore) == str and ignore in ohlc_columns:
                ohlc_columns.pop(ignore)
            elif type(ignore) == list:
                for key in ignore:
                    if key in ohlc_columns:
                        ohlc_columns.pop(key)
        if out_type == "dict":
            return ohlc_columns
        else:
            columns = [item for key, item in ohlc_columns.items()]
            return columns

    def revert_preprocesses(self, data: pd.DataFrame = None):
        if data is None:
            data = self.get_ohlc(disable_step=True)
        data = data.copy()

        columns_dict = self.get_ohlc_columns()
        if "Time" in columns_dict and columns_dict["Time"] is not None:
            date_column = columns_dict["Time"]
            columns = list(data.columns.copy())
            if date_column in columns:
                # date_data = data[date_column].copy()
                # df = df.set_index(date_column)
                columns.remove(date_column)
                data = data[columns]
        for ps in self.pre_process:
            data = ps.revert(data)
        return data

    def roll_ohlc_data(
        self,
        data: pd.DataFrame,
        to_frame: int = None,
        to_freq: str = None,
        grouped_by_symbol=True,
        Open="Open",
        High="High",
        Low="Low",
        Close="Close",
        Volume=None,
    ) -> pd.DataFrame:
        """Roll time series data by specified frequency.

        Args:
            data (pd.DataFrame): time series data. columns should be same as what get_ohlc_columns returns
            to_frame (int, optional): target frame minutes to roll data. If None, to_freq should be specified.
            freq (str, optional): target freq value defined in pandas. Defaults to None.
            grouped_by_symbol (bool, optional): specify if data is grouped_by_symbol or not. Defaults to True

        Raises:
            Exception: if both to_frame and to_freq are None

        Returns:
            pd.DataFrame: rolled data. Only columns handled on get_ohlc_columns are returned
        """
        if to_frame is None and to_freq is None:
            raise Exception("Either to_frame or freq should be provided.")

        if to_freq is None:
            freq = Frame.freq_str[to_frame]
        else:
            freq = to_freq

        if grouped_by_symbol and isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.swaplevel(0, 1)

        ohlc_columns_dict = self.get_ohlc_columns()
        rolled_data_dict = {}
        if Open:
            if Open in ohlc_columns_dict:
                opn_clm = ohlc_columns_dict[Open]
            else:
                opn_clm = Open
            rolled_opn = data[opn_clm].groupby(pd.Grouper(level=0, freq=freq)).first()
            rolled_data_dict[opn_clm] = rolled_opn
        if High:
            if High in ohlc_columns_dict:
                high_clm = ohlc_columns_dict[High]
            else:
                high_clm = High
            rolled_high = data[high_clm].groupby(pd.Grouper(level=0, freq=freq)).max()
            rolled_data_dict[high_clm] = rolled_high
        if Low:
            if Low in ohlc_columns_dict:
                low_clm = ohlc_columns_dict[Low]
            else:
                low_clm = Low
            rolled_low = data[low_clm].groupby(pd.Grouper(level=0, freq=freq)).min()
            rolled_data_dict[low_clm] = rolled_low
        if Close:
            if Close in ohlc_columns_dict:
                cls_clm = ohlc_columns_dict[Close]
            else:
                cls_clm = Close
            rolled_cls = data[cls_clm].groupby(pd.Grouper(level=0, freq=freq)).last()
            rolled_data_dict[cls_clm] = rolled_cls
        if Volume:
            if Volume in ohlc_columns_dict:
                vlm_clm = ohlc_columns_dict[Volume]
            else:
                vlm_clm = Volume
            rolled_vlm = data[vlm_clm].groupby(pd.Grouper(level=0, freq=freq)).sum()
            rolled_data_dict[vlm_clm] = rolled_vlm

        if len(rolled_data_dict) > 0:
            rolled_df = pd.concat(rolled_data_dict.values(), axis=1, keys=rolled_data_dict.keys())
            if grouped_by_symbol and isinstance(rolled_df.columns, pd.MultiIndex):
                data.columns = data.columns.swaplevel(0, 1)
                rolled_df.columns = rolled_df.columns.swaplevel(0, 1)
                rolled_df.sort_index(level=0, axis=1, inplace=True)
            return rolled_df
        else:
            logger.warning(f"no column found to roll. currently {ohlc_columns_dict}")
            return pd.DataFrame()

    def get_free_margin(self) -> float:
        return self.account.get_free_margin()

    def get_used_margin(self) -> float:
        return self.account.get_used_margin()
    
    def get_daily_max_loss(self) -> float:
        return self.account.get_daily_max_loss()

    def get_profit_loss(self) -> float:
        profit_loss = 0.0
        long_positions, short_positions = self.account.storage.get_positions()
        long_symbols = set([position.symbol for position in long_positions])
        short_symbols = set([position.symbol for position in short_positions])

        bid_rates = self.get_current_bid(list(long_symbols)) if len(long_symbols) > 0 else {}
        ask_rates = self.get_current_ask(list(short_symbols)) if len(short_symbols) > 0 else {}

        for position in long_positions:
            if isinstance(bid_rates, pd.Series) or isinstance(bid_rates, dict):
                current_bid = bid_rates.get(position.symbol, None)
            elif isinstance(bid_rates, (int, float)) or isinstance(bid_rates, int):
                current_bid = bid_rates
            else:
                logger.warning(f"Failed to get current bid for symbol {position.symbol}. It is not included in profit/loss calculation.")
                current_bid = None
            if current_bid is not None:
                profit_loss += (current_bid - position.price) * position.volume
            else:
                logger.warning(f"Failed to get current bid for symbol {position.symbol}. It is not included in profit/loss calculation.")
        for position in short_positions:
            if isinstance(ask_rates, pd.Series) or isinstance(ask_rates, dict):
                current_ask = ask_rates.get(position.symbol, None)
            elif isinstance(ask_rates, (int, float)) or isinstance(ask_rates, int):
                current_ask = ask_rates
            if current_ask is not None:
                profit_loss += (position.price - current_ask) * position.volume
            else:
                logger.warning(f"Failed to get current ask for symbol {position.symbol}. It is not included in profit/loss calculation.")
        return profit_loss

    def get_equity(self) -> float:
        """
            calculate current equity by adding free margin and unrealized PnL of open positions
        Returns:
            float: current equity
        """
        equity = self.account.free_margin
        profit_loss = self.get_profit_loss()
        equity += profit_loss
        return equity

    def get_balance(self) -> float:
        return self.account.get_balance()

    def get_open_positions(self) -> tuple[list[Position], list[Position]]:
        return self.account.storage.get_positions()

    def get_symbols(self):
        if self._symbols is None or len(self._symbols) == 0:
            ohlc = self.get_ohlc(slice(None), length=1, disable_step=True)
            symbols = fprocess.ohlc.get_symbols(ohlc)
            if symbols is None:
                self._symbols = []
            else:
                self._symbols = list(symbols)
        return self._symbols

    def get_portfolio(self) -> tuple:
        portfolio = {"long": {}, "short": {}}
        long_positions, short_positions = self.account.storage.get_positions()
        ask_symbols = []
        ask_position_states = []
        if len(long_positions) > 0:
            for position in long_positions:
                symbol = position.symbol
                ask_symbols.append(symbol)
                if symbol in portfolio["long"]:
                    portfolio["long"][symbol].append(position)
                else:
                    portfolio["long"][symbol] = [position]
                    bid_rates = self.get_current_bid(list(set(ask_symbols)))
            if isinstance(bid_rates, pd.Series):
                get_bid_rate = lambda symbol: bid_rates[symbol]
            else:
                get_bid_rate = lambda symbol: bid_rates
            for symbol, positions in portfolio["long"].items():
                bid_rate = get_bid_rate(symbol)
                for position in positions:
                    profit = (bid_rate - position.price) * position.volume
                    profit_rate = bid_rate / position.price
                    ask_position_states.append((symbol, position.price, position.volume, bid_rate, profit, profit_rate))

        bid_symbols = []
        bid_position_states = []
        if len(short_positions) > 0:
            for position in short_positions:
                symbol = position.symbol
                bid_symbols.append(symbol)
                if symbol in portfolio["short"]:
                    portfolio["short"][symbol].append(position)
                else:
                    portfolio["short"][symbol] = [position]
            ask_rates = self.get_current_ask(list(set(bid_symbols)))
            if isinstance(ask_rates, pd.Series):
                get_ask_rate = lambda symbol: ask_rates[symbol]
            else:
                get_ask_rate = lambda symbol: ask_rates
            for symbol, positions in portfolio["short"].items():
                ask_rate = get_ask_rate(symbol)
                for position in positions:
                    profit = (position.price - ask_rate) * position.volume
                    profit_rate = position.price / ask_rate
                    bid_position_states.append((symbol, position.price, position.volume, ask_rate, profit, profit_rate))
        return ask_position_states, bid_position_states

    def seed(self, seed=None):
        if seed is None:
            seed = 1017
        random.seed(seed)
        np.random.seed(seed)
        self.seed_value = seed
        self.seed_value = seed
