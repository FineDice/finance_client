import datetime
import logging
import os
import random
import threading
import traceback
from time import sleep
from types import SimpleNamespace
from typing import List, Union

import MetaTrader5 as mt5
import numpy
import pandas as pd

from finance_client.config.model import AccountRiskConfig, SymbolRiskConfig
from finance_client.risk_manager.risk_options.risk_option import RiskOption

from .. import enum
from .. import frames as Frame
from ..enum import OrderStateUnknown
from ..client_base import ClientBase
from ..position import ClosedResult, Order, ORDER_TYPE, Position, POSITION_SIDE

try:
    from ..fprocess.fprocess.csvrw import (get_datafolder_path, read_csv,
                                           write_df_to_csv)
except ImportError:
    from ..fprocess.csvrw import get_datafolder_path, read_csv, write_df_to_csv

logger = logging.getLogger(__name__)


class RequestBase:

    def __init__(self, price: float, volume: float):
        self.price = price
        self.volume = volume

    @property
    def price(self):
        return self._price

    @price.setter
    def price(self, value):
        if isinstance(value, float) is False:
            try:
                value = float(value)
            except Exception:
                logger.exception(f"price should be float type: {value}")
                raise ValueError(f"price should be float type: {value}")
        self._price = value

    @property
    def volume(self):
        return self._volume

    @volume.setter
    def volume(self, value):
        if isinstance(value, float) is False:
            try:
                value = float(value)
            except Exception:
                logger.exception(f"volume should be float type: {value}")
                raise ValueError(f"volume should be float type: {value}")
        self._volume = value


class OrderRequest(RequestBase):

    def __init__(self, symbol: str, price: float, volume: float, tp: float = None, sl: float = None, dev: int = None):
        self.symbol = symbol
        info = mt5.symbol_info(symbol)
        if info is None:
            raise ValueError(f"Symbol not found: {symbol}")
        volume_min = info.volume_min
        if volume < volume_min:
            raise ValueError(f"volume {volume} is less than minimum volume {volume_min} for symbol {symbol}")
        point = info.point
        if (volume * point) < volume_min != 0:
            order_volume = volume
        else:
            order_volume = volume * point
        self.tp = tp
        self.sl = sl
        self.dev = dev
        super().__init__(price, order_volume)

    @property
    def symbol(self):
        return self._symbol

    @symbol.setter
    def symbol(self, value):
        if not isinstance(value, str):
            logger.error(f"symbol should be str type: {value}")
            raise ValueError(f"symbol should be str type: {value}")
        self._symbol = value

    @property
    def tp(self):
        return self._tp

    @tp.setter
    def tp(self, value):
        if value is not None:
            if isinstance(value, float) is False:
                try:
                    value = float(value)
                except Exception:
                    logger.exception(f"tp should be float type: {value}")
                    raise ValueError(f"tp should be float type: {value}")
        self._tp = value

    @property
    def sl(self):
        return self._sl

    @sl.setter
    def sl(self, value):
        if value is not None:
            if isinstance(value, float) is False:
                try:
                    value = float(value)
                except Exception:
                    logger.exception(f"sl should be float type: {value}")
                    raise ValueError(f"sl should be float type: {value}")
        self._sl = value

    @property
    def dev(self):
        return self._dev

    @dev.setter
    def dev(self, value):
        if value is not None:
            if isinstance(value, int) is False:
                try:
                    value = int(value)
                except Exception:
                    logger.exception(f"deviation should be int type: {value}")
                    raise ValueError(f"deviation should be int type: {value}")
        self._dev = value


class CloseRequest(RequestBase):

    def __init__(self, symbol: str, price: float, volume: float, position: int):
        self.symbol = symbol
        self.position = position
        info = mt5.symbol_info(symbol)
        if info is None:
            raise ValueError(f"Symbol not found: {symbol}")
        volume_min = info.volume_min
        if volume < volume_min:
            raise ValueError(f"volume {volume} is less than minimum volume {volume_min} for symbol {symbol}")
        point = info.point
        if (volume * point) < volume_min != 0:
            order_volume = volume
        else:
            order_volume = volume * point
        super().__init__(price, order_volume)

    @property
    def symbol(self):
        return self._symbol

    @symbol.setter
    def symbol(self, value):
        if not isinstance(value, str):
            logger.error(f"symbol should be str type: {value}")
            raise ValueError(f"symbol should be str type: {value}")
        self._symbol = value

    @property
    def position(self):
        return self._position

    @position.setter
    def position(self, value):
        if not isinstance(value, int):
            if hasattr(value, "order"):
                value = value.order
            try:
                value = int(value)
            except Exception:
                logger.exception(f"position id should be int type: {value}")
                raise ValueError(f"position id should be int type: {value}")
        self._position = value


class MT5Client(ClientBase):
    kinds = "mt5"

    AVAILABLE_FRAMES = {
        Frame.MIN1: mt5.TIMEFRAME_M1,
        Frame.MIN5: mt5.TIMEFRAME_M5,
        Frame.MIN10: mt5.TIMEFRAME_M10,
        Frame.MIN30: mt5.TIMEFRAME_M30,
        Frame.H1: mt5.TIMEFRAME_H1,
        Frame.H2: mt5.TIMEFRAME_H2,
        Frame.H4: mt5.TIMEFRAME_H4,
        Frame.H8: mt5.TIMEFRAME_H8,
        Frame.D1: mt5.TIMEFRAME_D1,
        Frame.W1: mt5.TIMEFRAME_W1,
        Frame.MO1: mt5.TIMEFRAME_MN1,
    }

    AVAILABLE_FRAMES_STR = {
        Frame.MIN1: "min1",
        Frame.MIN5: "min5",
        Frame.MIN10: "min10",
        Frame.MIN30: "min30",
        Frame.H1: "h1",
        Frame.H2: "h2",
        Frame.H4: "h4",
        Frame.H8: "h8",
        Frame.D1: "d1",
        Frame.W1: "w1",
        Frame.MO1: "m1",
    }

    LAST_IDX = {
        Frame.H2: 12 * 12 * 560,
        Frame.H4: 43930,
        Frame.H8: int(12 * 12 * 560 / 4) + 5400,
        Frame.D1: 13301,
        Frame.W1: 2681,
    }

    ohlc_columns = {
        "Open": "open",
        "High": "high",
        "Low": "low",
        "Close": "close",
        "Volume": "tick_volume",
        "Spread": "spread",
        "Time": "time",
    }

    # Set per instance by __init__. The class default keeps clients created without
    # __init__ (offline tests) on the behaviour from before magic existed.
    magic = None

    # Resend guard (see __request_order).
    _MAX_RESEND = 3
    # MT5 trade server return codes (MqlTradeResult.retcode) of a failed reply, by what the reply itself
    # says about execution. Only these are taken as "the server did not execute the request":
    _RETCODES_NOT_EXECUTED = frozenset(
        {
            10004,  # REQUOTE
            10006,  # REJECT
            10007,  # CANCEL (request canceled by trader)
            10013,  # INVALID
            10014,  # INVALID_VOLUME
            10015,  # INVALID_PRICE
            10016,  # INVALID_STOPS
            10017,  # TRADE_DISABLED
            10018,  # MARKET_CLOSED
            10019,  # NO_MONEY
            10020,  # PRICE_CHANGED
            10021,  # PRICE_OFF
            10022,  # INVALID_EXPIRATION
            10024,  # TOO_MANY_REQUESTS
            10025,  # NO_CHANGES
            10026,  # SERVER_DISABLES_AT
            10027,  # CLIENT_DISABLES_AT
            10029,  # FROZEN
            10030,  # INVALID_FILL
            10032,  # ONLY_REAL
            10033,  # LIMIT_ORDERS
            10034,  # LIMIT_VOLUME
            10035,  # INVALID_ORDER
            10036,  # POSITION_CLOSED
            10038,  # INVALID_CLOSE_VOLUME
            10039,  # CLOSE_ORDER_EXIST
            10040,  # LIMIT_POSITIONS
            10041,  # REJECT_CANCEL
            10042,  # LONG_ONLY
            10043,  # SHORT_ONLY
            10044,  # CLOSE_ONLY
            10045,  # FIFO_CLOSE
            10046,  # HEDGE_PROHIBITED
        }
    )
    # ...and of those, the ones resent when the request could add exposure: REJECT, and only when the
    # reply carries no order ticket (result.order == 0), the same condition as master's resend. A REJECT
    # that carries a ticket (result.order != 0) is not resent: like TIMEOUT 10012, CONNECTION 10031,
    # ERROR 10011, ORDER_CHANGED 10023, LOCKED 10028, an unknown code, or no reply at all, it may hide
    # an execution, so the account is checked instead.
    _RETCODES_RESEND = frozenset({10006})
    # After such a reply the account is checked to find the execution: wait _RESEND_RECHECK_WAIT before
    # each of _RESEND_RECHECK_COUNT checks. Not finding it is not proof that it wasn't executed (it can
    # show up later), so it ends as OrderStateUnknown, never as a resend. Tune both per client
    # (resend_check_wait / resend_check_count) once the real delay is measured. Defaults: 1 s, 2 checks.
    _RESEND_RECHECK_WAIT = 1.0
    _RESEND_RECHECK_COUNT = 2
    _RESEND_HISTORY_WINDOW = datetime.timedelta(days=1)  # +/- around now; MT5 history times are server wall clock
    _SEND_EXECUTED, _SEND_UNKNOWN = "executed", "unknown"

    @staticmethod
    def _validate_magic(magic):
        if magic is None:
            return None
        if isinstance(magic, bool):
            raise ValueError(f"magic should be int: {magic}")
        try:
            value = int(magic)
        except Exception:
            raise ValueError(f"magic should be int: {magic}")
        if value != magic or not (0 < value < 2**64):
            # 0 is what every manual/unspecified order carries, so it can't identify a client.
            raise ValueError(f"magic should be an integer in 1..2**64-1: {magic}")
        return value

    def _request_magic(self, default=0):
        """Magic to put on an outgoing order: the client's magic if set, else the previous per-call value.

        Without a client magic *default* is returned unchanged, including None (what a limit/stop order
        called without order_number has always sent).
        """
        if self.magic is not None:
            return self.magic
        return default

    @staticmethod
    def _validate_resend_check(wait, count):
        if wait is not None:
            if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not (0 <= wait < float("inf")):
                raise ValueError(f"resend_check_wait should be a number of seconds >= 0: {wait}")
            wait = float(wait)
        if count is not None:
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise ValueError(f"resend_check_count should be an int >= 1: {count}")
        return wait, count

    def _request_comment(self):
        if self.user_name is not None:
            return self.user_name
        if self.magic is not None:
            # An empty comment marks a manual trade; keep magic clients' orders distinguishable from those.
            return f"magic_{self.magic}"[:31]
        return ""

    def _is_own(self, item) -> bool:
        """Whether an MT5 position/order/deal belongs to this client.

        user_name None and magic None: everything in the account (unchanged).
        user_name set: comment must equal user_name (unchanged).
        magic set: magic must also equal this client's magic.
        """
        if self.user_name is not None and item.comment != self.user_name:
            return False
        if self.magic is not None and getattr(item, "magic", None) != self.magic:
            return False
        return True

    def login(self, id, password, server):
        return mt5.login(
            id,
            password=password,
            server=server,
        )

    def get_additional_params(self):
        logger.warning("parameters are not saved for mt5 as credentials are included.")
        return {}

    def __init__(
        self,
        id,
        password,
        server,
        account_risk_config: str|AccountRiskConfig = None,
        symbol_risk_config: str|SymbolRiskConfig = None,
        simulation=True,
        frame=5,    
        observation_length=None,
        point_unit=None,
        back_test=False,
        auto_index=False,
        do_render=False,
        free_margin=1000000,
        storage=None,
        log_storage=None,
        seed=1017,
        user_name=None,
        idc_process=None,
        std_processes=None,
        start_index: int = None,
        risk_option: RiskOption = None,
        magic: int = None,
        resend_check_wait: float = None,
        resend_check_count: int = None,
    ):
        """Trade Client for MT5 server

        Args:
            id (int): login id of MT5 server
            password (str): login password of MT5 server
            server (str): name of MT5 server
            simulation (bool, optional): If simulation is True, don't send an order to MT5 server. Defaults to True.
            account_risk_config (str|AccountRiskConfig, optional): account risk configuration. Defaults to None.
            symbol_risk_config (str|SymbolRiskConfig, optional): symbol risk configuration. Defaults to None.
            frame (int, optional): specify default frame. Defaults to 5.
            observation_length (int, optional): specify default length to get ohlc. Defaults to None.
            point_unit (float, optional): specify order unit to override default one if you need. If None, the unit is automatically detected.
            back_test (bool, optional): if back_test is True, OHLC is retrieved based on sim_index. Defaults to False.
            auto_index (bool, optional): automatically step index when backtest is True. Defaults to False.
            do_render (bool, optional): If True, rendere OHLC when it is retrieved by get_ohlc. Defaults to False.
            free_margin (int, optional): Defaults to 1000000.
            storage (db.PositionStorageBase, optional): Storage to store positions. Defaults to None.
            log_storage (db.TradeLogStorageBase, optional): Storage to store trade logs. Defaults to None.
            seed (int, optional): _description_. Defaults to 1017.
            user_name (str, optional): user name to separate info (e.g. position) within the same provider. Defaults to None. It means client doesn't care users.
            idc_process (list[fprocess.ProcessBase], optional): list of indicator process to apply them when get_ohlc is called. Defaults to None.
            std_processes (list[fprocess.ProcessBase], optional): list of standalization process to apply them when get_ohlc is called. Defaults to None.
            start_index (int, optional): start index for backtest. If None, default index is used. Defaults to None.
            risk_option (RiskOption, optional): risk option to apply when trading. Defaults to None.
            magic (int, optional): MT5 magic number put on every order this client sends, and used together with
                user_name to tell this client's positions/orders apart. Defaults to None: orders keep the previous
                magic (0 for market orders, a per-order number for limit/stop orders) and ownership is decided by
                comment (user_name) only, exactly as before.
            resend_check_wait (float, optional): seconds to wait before each account check after a reply that
                leaves execution unknown (timeout, connection error, ...). Defaults to None (class default, 1.0).
            resend_check_count (int, optional): how many account checks to make to find such an execution.
                Defaults to None (class default, 2). The order is never resent after such a reply: if no check
                finds the execution, the result is OrderStateUnknown (the caller checks the account first).
        """
        self.magic = self._validate_magic(magic)
        wait, count = self._validate_resend_check(resend_check_wait, resend_check_count)
        if wait is not None:
            self._RESEND_RECHECK_WAIT = wait
        if count is not None:
            self._RESEND_RECHECK_COUNT = count
        super().__init__(
            free_margin=free_margin,
            frame=frame,
            observation_length=observation_length,
            account_risk_config=account_risk_config,
            symbol_risk_config=symbol_risk_config,
            provider=server,
            do_render=do_render,
            enable_trade_log=False,
            storage=storage,
            user_name=user_name,
            idc_process=idc_process,
            pre_process=std_processes,
            log_storage=log_storage,
            risk_option=risk_option,
        )
        self.back_test = back_test
        self._budget_cap = float(free_margin)
        self.debug = False
        self.provider = server
        isWorking = mt5.initialize()
        if not isWorking:
            err_txt = f"initialize() failed, error code = {mt5.last_error()}"
            logger.error(err_txt)
            raise Exception(err_txt)
        logger.info(f"MetaTrader5 package version {mt5.__version__}")
        # When the terminal is already logged in to this account, reuse that session:
        # an account with OTP enabled rejects a password-only mt5.login() (-7,
        # "Unsupported authorization mode") even though the terminal works.
        current = mt5.account_info()
        if current is not None and current.login == int(id) and (not server or current.server == server):
            authorized = True
        else:
            authorized = mt5.login(
                id,
                password=password,
                server=server,
            )
        if not authorized:
            err_txt = "User Authorization Failed"
            logger.error(err_txt)
            raise Exception(err_txt)
        self.frame = frame
        self.point_unit = point_unit
        try:
            self.mt5_frame = self.AVAILABLE_FRAMES[frame]
        except Exception as e:
            raise e

        account_info = mt5.account_info()
        if account_info is None:
            logger.warning("Retreiving account information failed. Please check your internet connection.")
            self.leverage = 1
        else:
            self.leverage = account_info.leverage
        logger.debug(f"Balance: {account_info}")

        if self.back_test:
            if frame is None or frame > Frame.W1:
                raise ValueError("back_test mode is available only for less than W1 for now")
            if type(seed) == int:
                random.seed(seed)
            else:
                random.seed(1017)
            # self._step_index = random.randrange(int(12*24*347*0.2), 12*24*347 - 30) ##only for M5
            if start_index is None:
                if frame >= Frame.H2:
                    if frame in self.LAST_IDX:
                        self._step_index = self.LAST_IDX[frame]
                    else:
                        raise ValueError(f"unexpected Frame is specified: {frame}")
                else:
                    self._step_index = 12 * 24 * 345
            else:
                if back_test is False:
                    logger.warning("start_index is available only when back_test is True")
                if start_index <= 0:
                    raise ValueError("start_index should be non-negative integer")
                self._step_index = start_index
            self.sim_initial_index = self._step_index
            self.auto_index = auto_index
            if auto_index:
                self.__next_time = None

        self.simulation = simulation
        self.back_test = back_test
        if simulation and auto_index:
            logger.warning("auto index feature is applied only for back test.")
        if back_test or simulation:
            self.__ignore_order = True
        else:
            self.__ignore_order = False

    def __get_provider_string(self):
        return os.path.join(self.kinds, self.provider)

    def _get_default_path(self):
        data_folder = get_datafolder_path()
        return os.path.join(data_folder, self.__get_provider_string())

    def _get_columns_from_data(self, symbol=slice(None)):
        # disable auto index and rendering option
        temp = self.auto_index
        self.auto_index = False
        temp_r = self.do_render
        self.do_render = False
        if symbol is None or symbol == slice(None):
            symbol = ["USDJPY"]
        data = self.get_ohlc(symbol, 1)
        # revert options
        self.auto_index = temp
        self.do_render = temp_r

        return data.columns

    def __check_args(self, symbol, price, volume, dev=None, sl=None, tp=None, result=None):
        if not isinstance(symbol, str):
            logger.error(f"symbol should be str type: {symbol}")
            return False
        if not isinstance(price, float):
            try:
                price = float(price)
            except Exception:
                logger.exception(f"price should be float type: {price}")
                return False
        if not isinstance(volume, float):
            try:
                volume = float(volume)
            except Exception:
                logger.exception(f"volume should be int or float type: {volume}")
                return False
        if dev is not None:
            if not isinstance(dev, int):
                try:
                    dev = int(dev)
                except Exception:
                    logger.exception(f"deviation should be int type: {dev}")
                    return False
        if sl is not None:
            if not isinstance(sl, float):
                try:
                    sl = float(sl)
                except Exception:
                    logger.exception(f"sl should be float type: {sl}")
                    return False
        if tp is not None:
            if not isinstance(tp, float):
                try:
                    tp = float(tp)
                except Exception:
                    logger.exception(f"tp should be float type: {tp}")
                    return False
        if result is not None:
            if not (isinstance(result, int) or hasattr(result, "order")):
                logger.error(f"result should be int type or have order attribute: {result}")
                return False
        return True

    def __generate_common_request(self, action, symbol, _type, vol, price, dev, sl=None, tp=None, magic=0, position=None, order=None, expiration=None):
        if not self.__check_args(symbol, price, vol, dev, sl, tp):
            return None
        if expiration is not None:
            import datetime as _dt
            if isinstance(expiration, (int, float)):
                expiration = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=expiration)
            # ORDER_TIME_SPECIFIED (2) = good-till-date; fall back to literal 2 for older builds
            type_time = getattr(mt5, "ORDER_TIME_SPECIFIED", 2)
        else:
            type_time = mt5.ORDER_TIME_GTC
        request = {
            "action": action,
            "symbol": symbol,
            "volume": vol,
            "price": price,
            "deviation": dev,
            "magic": magic,
            "type_time": type_time,
            "type": _type,
            "type_filling": mt5.ORDER_FILLING_IOC,
            "comment": self._request_comment(),
        }
        if expiration is not None:
            request["expiration"] = expiration
        if sl is not None:
            request["sl"] = sl
        if tp is not None:
            request["tp"] = tp
        if position is not None:
            request["position"] = position
        if order is not None:
            request["order"] = order
        return request

    def __check_trade_result(self, result):
        logger.debug(f"order result: {result}")
        if result is None:
            logger.error(f"order failed. result is None.")
            return enum.TRADE_ERROR
        # Decide by retcode first: requests that create no order (SL/TP
        # modification via TRADE_ACTION_SLTP) succeed with order == 0, which
        # the order == 0 check below reported as "order failed due to Request
        # executed, retcode=10009" — the agent was told its breakeven SL was
        # rejected when the broker had actually applied it.
        if result.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
            logger.info(f"order success {result.comment}")
            return enum.TRADE_DONE
        if result.retcode == mt5.TRADE_RETCODE_DONE_PARTIAL:
            logger.warning(f"order partially done {result.comment}")
            return enum.TRADE_PARTIAL_DONE
        if result.order == 0:
            # order failed
            logger.error(f"order failed due to {result.comment}, retcode={result.retcode}")
            retcode = result.retcode
            if retcode in [mt5.TRADE_RETCODE_REQUOTE, mt5.TRADE_RETCODE_PRICE_CHANGED]:
                # if client changed order price, it may be accepted
                return enum.TRADE_PRICE_CHANGED
            if retcode in [mt5.TRADE_RETCODE_TOO_MANY_REQUESTS]:
                # if client try again, it may be accepted
                return enum.TRADE_TOO_MANY_REQUESTS
            if retcode in [mt5.TRADE_RETCODE_REJECT, mt5.TRADE_RETCODE_TIMEOUT, mt5.TRADE_RETCODE_CONNECTION]:
                # if client try again later, it may be accepted
                return enum.TRADE_CONTEXT_BUSY
            if retcode in [mt5.TRADE_RETCODE_NO_MONEY]:
                return enum.TRADE_NO_MONEY
        else:
            if result.retcode == mt5.TRADE_RETCODE_DONE:
                # success
                logger.info(f"order success {result.comment}")
                return enum.TRADE_DONE
            elif result.retcode == mt5.TRADE_RETCODE_DONE_PARTIAL:
                logger.warning(f"order partially done {result.comment}")
                return enum.TRADE_PARTIAL_DONE
            else:
                # unkown state
                logger.error(f"order failed due to unkown reason: {result.comment}, retcode={result.retcode}")
                return enum.TRADE_ERROR

    @staticmethod
    def _round_prices(request):
        """Round price/sl/tp to the symbol's digits: MT5 rejects e.g. a USDJPY limit at
        157.8956 ("Invalid price"), and agents compute such levels from indicators."""
        symbol = request.get("symbol")
        if symbol is None and request.get("order") is not None:
            orders = mt5.orders_get(ticket=int(request["order"]))
            symbol = orders[0].symbol if orders else None
        info = mt5.symbol_info(symbol) if symbol else None
        if info is None:
            return request
        for key in ("price", "sl", "tp", "stoplimit"):
            if request.get(key) is not None:
                request[key] = round(float(request[key]), info.digits)
        return request

    def __request_order(self, request):
        """Send *request*. A request that could be executed twice is resent only when the reply proves it wasn't executed.

        Requests that add exposure when repeated (opening market orders, placing limit/stop orders,
        closing a position):
          - REJECT (_RETCODES_RESEND) with result.order == 0
                                                       -> resent after 1 s, up to _MAX_RESEND times (master's condition)
          - other "not executed" replies (_RETCODES_NOT_EXECUTED: invalid stops, no money, requote, ...)
                                                       -> plain failure, no resend (as before)
          - REJECT with a ticket (result.order != 0), or any other failed reply (timeout, connection
            error, request processing error, unknown code)
                                                       -> never resent. The account is checked (_RESEND_RECHECK_COUNT
                                                          times, waiting _RESEND_RECHECK_WAIT before each):
              executed found -> success with the ticket that was found
              otherwise      -> (False, OrderStateUnknown(...)). Not finding it doesn't prove it wasn't executed.
          - order_send() returned None (the terminal didn't answer) -> (False, OrderStateUnknown(...)), no resend
        "Otherwise" includes a terminal that is not connected to the trade server (its lists are stale).
        Modify/remove/SL-TP requests don't add exposure when repeated and are resent as before
        (REJECT/TIMEOUT/CONNECTION, up to _MAX_RESEND times).
        """
        request = self._round_prices(request)
        snapshot = self._snapshot_before_send(request)
        retry = 0
        while True:
            result = mt5.order_send(request)
            retcode = self.__check_trade_result(result)
            if retcode in [enum.TRADE_DONE, enum.TRADE_PARTIAL_DONE]:
                return True, result
            error_details = mt5.last_error()[1] if result is None else result.comment
            if snapshot is None:
                # modify/remove/SL-TP: unchanged
                resend = retcode == enum.TRADE_CONTEXT_BUSY
            elif result is None:
                msg = f"order state unknown: order_send returned None ({error_details}). Not resent; check positions/orders before retrying."
                logger.error(msg)
                return False, OrderStateUnknown(msg)
            elif result.retcode in self._RETCODES_RESEND and result.order == 0:
                resend = True
            elif result.retcode in self._RETCODES_NOT_EXECUTED and result.retcode not in self._RETCODES_RESEND:
                resend = False
            else:
                # The reply doesn't say whether it was executed. _state_after_failed_send waits before each check.
                state, found = self._state_after_failed_send(request, snapshot)
                if state == self._SEND_EXECUTED:
                    logger.warning(f"order reported '{error_details}' but was executed (ticket {found.order}); not resending.")
                    return True, found
                msg = (
                    f"order state unknown after '{error_details}' (retcode={result.retcode}): {found}. "
                    "Not resent; check positions/orders before retrying."
                )
                logger.error(msg)
                return False, OrderStateUnknown(msg)
            if not resend:
                return False, error_details
            if retry >= self._MAX_RESEND:
                logger.error(f"order failed after {retry} retries: {error_details}")
                return False, error_details
            sleep(1)
            retry += 1

    # ---- resend guard -------------------------------------------------------------------

    def _history_window(self):
        now = datetime.datetime.now(tz=datetime.timezone.utc)
        return now - self._RESEND_HISTORY_WINDOW, now + self._RESEND_HISTORY_WINDOW

    def _terminal_connected(self) -> bool:
        """Whether the terminal is connected to the trade server.

        orders_get/history_orders_get/positions_get answer from the terminal's local copy of the account;
        while it is disconnected, an order the server executed is missing from them. Their answer can't
        tell "not executed" from "not seen yet" then, so the guard treats it as a failed query.
        """
        try:
            info = mt5.terminal_info()
        except Exception:
            logger.exception("terminal_info failed in the resend guard")
            return False
        connected = getattr(info, "connected", None) if info is not None else None
        if not (isinstance(connected, (bool, numpy.bool_)) and bool(connected)):
            logger.warning(f"terminal is not connected to the trade server (terminal_info().connected={connected!r}); account state can't be trusted")
            return False
        return True

    def _orders_for_symbol(self, symbol):
        """Active + historical orders of *symbol* around now, or None if MT5 couldn't be queried (or isn't connected)."""
        if not self._terminal_connected():
            return None
        try:
            active = mt5.orders_get(symbol=symbol)
            history = mt5.history_orders_get(*self._history_window())
        except Exception:
            logger.exception("querying orders for the resend guard failed")
            return None
        if active is None or history is None:
            logger.warning(f"querying orders for the resend guard returned None: {mt5.last_error()}")
            return None
        return [o for o in list(active) + list(history) if o.symbol == symbol]

    def _position_volume(self, ticket):
        """Open volume of position *ticket* (0.0 if it is not open), or None if MT5 couldn't be queried (or isn't connected)."""
        if not self._terminal_connected():
            return None
        try:
            positions = mt5.positions_get(ticket=int(ticket))
        except Exception:
            logger.exception("querying the position for the resend guard failed")
            return None
        if positions is None:
            logger.warning(f"querying the position for the resend guard returned None: {mt5.last_error()}")
            return None
        return float(sum(float(p.volume) for p in positions))

    def _snapshot_before_send(self, request):
        """What the account looks like before the first send, for requests a resend could duplicate.

        Returns None for requests that are safe to resend (modify/remove/SL-TP). A snapshot whose
        values are None (query failed) still lets the first send go out, as before, but makes a
        later timeout end as "unknown" instead of a blind resend.
        """
        action = request.get("action")
        if action == mt5.TRADE_ACTION_DEAL and request.get("position") is not None:
            return {"kind": "close", "volume": self._position_volume(request["position"])}
        if action in (mt5.TRADE_ACTION_DEAL, mt5.TRADE_ACTION_PENDING):
            orders = self._orders_for_symbol(request.get("symbol"))
            return {"kind": "open", "tickets": None if orders is None else {o.ticket for o in orders}}
        return None

    @staticmethod
    def _close_enough(a, b, rel=1e-9):
        return abs(float(a) - float(b)) <= rel * max(1.0, abs(float(a)), abs(float(b)))

    @staticmethod
    def _is_other_position_order(order) -> bool:
        """Whether *order* acts on a position other than the one it opened itself (e.g. a close/reduce order).

        MT5 gives a position the ticket of the order that opened it, so an opening order has position_id
        0 (pending/not filled yet) or its own ticket. A close of an existing position has the same
        symbol, volume and comment as an opposite-side open, so it must not be taken for the new order.
        """
        position_id = getattr(order, "position_id", 0) or 0
        return position_id not in (0, order.ticket)

    @staticmethod
    def _is_program_order(order) -> bool:
        """False for an order placed by hand (desktop/mobile/web terminal); True if sent by a program or unknown.

        With user_name None (comment "") and no magic, a request looks exactly like a manual trade; the
        order's reason (ORDER_REASON_EXPERT for MQL5/Python API orders) is what tells them apart.
        """
        reason = getattr(order, "reason", None)
        if reason is None:
            return True
        manual_reasons = (("ORDER_REASON_CLIENT", 0), ("ORDER_REASON_MOBILE", 1), ("ORDER_REASON_WEB", 2))
        manual = tuple(getattr(mt5, name, default) for name, default in manual_reasons)
        return reason not in manual

    def _order_matches_request(self, order, request) -> bool:
        comment = request.get("comment") or ""
        if order.comment not in (comment, comment[:31]):
            return False
        # a request sent with magic None is stored by MT5 with magic 0
        if order.type != request.get("type") or getattr(order, "magic", None) != (request.get("magic") or 0):
            return False
        if self._is_other_position_order(order) or not self._is_program_order(order):
            # not this request: falls into "other new orders", which makes the state unknown
            return False
        if not self._close_enough(order.volume_initial, request.get("volume")):
            return False
        if request.get("action") == mt5.TRADE_ACTION_PENDING and not self._close_enough(order.price_open, request.get("price")):
            return False
        return True

    def _state_after_failed_send(self, request, snapshot):
        """(state, detail) after a reply that leaves execution unknown: _SEND_EXECUTED or _SEND_UNKNOWN.

        detail is a result-like object with .order when executed, else the reason it is unknown. There is
        no "not executed" outcome: an order that is not found yet may still show up, so it is never resent.
        """
        if snapshot["kind"] == "close":
            return self._close_state(request, snapshot)
        known = snapshot["tickets"]
        if known is None:
            return self._SEND_UNKNOWN, "orders could not be queried before sending"
        for _ in range(self._RESEND_RECHECK_COUNT):
            sleep(self._RESEND_RECHECK_WAIT)
            orders = self._orders_for_symbol(request.get("symbol"))
            if orders is None:
                return self._SEND_UNKNOWN, "orders could not be queried after the failure"
            # An order can be listed twice (active list and history) while it changes state.
            new = list({o.ticket: o for o in orders if o.ticket not in known}.values())
            # A matching order the broker cancelled/rejected was not executed and can't become so.
            dead_states = (mt5.ORDER_STATE_CANCELED, mt5.ORDER_STATE_REJECTED)
            matches, others = [], []
            for o in new:
                if self._order_matches_request(o, request):
                    if o.state not in dead_states:
                        matches.append(o)
                else:
                    others.append(o)
            if len(matches) == 1:
                found = matches[0]
                return self._SEND_EXECUTED, SimpleNamespace(order=found.ticket, retcode=None, comment="executed despite failure reply")
            if len(matches) > 1:
                return self._SEND_UNKNOWN, f"{len(matches)} new orders match the request: {[o.ticket for o in matches]}"
            if others:
                return self._SEND_UNKNOWN, f"new orders on {request.get('symbol')} that don't match the request: {[o.ticket for o in others]}"
        return self._SEND_UNKNOWN, f"no executed order found in {self._RESEND_RECHECK_COUNT} checks (it may still show up)"

    def _close_state(self, request, snapshot):
        before = snapshot["volume"]
        if before is None:
            return self._SEND_UNKNOWN, "position could not be queried before sending"
        requested = float(request.get("volume"))
        for _ in range(self._RESEND_RECHECK_COUNT):
            sleep(self._RESEND_RECHECK_WAIT)
            after = self._position_volume(request["position"])
            if after is None:
                return self._SEND_UNKNOWN, "position could not be queried after the failure"
            if self._close_enough(after, before):
                continue
            closed = before - after
            if self._close_enough(closed, requested) or (after == 0.0 and requested >= before):
                return self._SEND_EXECUTED, SimpleNamespace(order=0, retcode=None, comment="executed despite failure reply")
            return self._SEND_UNKNOWN, f"position {request['position']} volume changed {before} -> {after}, requested {requested}"
        checks = self._RESEND_RECHECK_COUNT
        return self._SEND_UNKNOWN, f"position {request['position']} volume unchanged in {checks} checks (the close may still show up)"

    def __get_attr_from_info(self, symbol, attr: str, retry=1):
        info = mt5.symbol_info(symbol)
        if info is None:
            logger.debug(f"failed to get {attr} from {symbol}")
            sleep(pow(2, retry))
            if retry <= 3:
                return self.__get_attr_from_info(symbol, attr, retry + 1)
            else:
                return pd.NA
        else:
            return getattr(info, attr)

    def get_current_ask(self, symbols):
        if symbols is None or symbols == slice(None) or len(symbols) == 0:
            stack = "".join(traceback.format_stack())
            logger.error(f"symbol is mandatory to get current ask\n{stack}")
            return None
        if isinstance(symbols, str):
            symbols = [symbols]
        if self.back_test:
            if len(symbols) == 1:
                df = self.__download(length=1, symbol=symbols[0], frame=self.mt5_frame, index=self._step_index - 1)
            else:
                df = pd.DataFrame()
                for symbol in symbols:
                    symbol_tick = self.__download(length=1, symbol=symbol, frame=self.mt5_frame, index=self._step_index - 1)
                    symbol_tick.index = [symbol]
                    df = pd.concat(df, symbol_tick)
            ohlc_columns = self.get_ohlc_columns()
            open_column = ohlc_columns["Open"]
            high_column = ohlc_columns["High"]

            ask_srs = random.uniform(df[open_column].iloc[0], df[high_column].iloc[0])
            return ask_srs
        else:
            ask_values = {}
            for symbol in symbols:
                ask_values[symbol] = [self.__get_attr_from_info(symbol, "ask")]
            ask_srs = pd.DataFrame.from_dict(ask_values).iloc[0]
        if len(symbols) == 1:
            ask_srs = ask_srs[symbols[0]]
        return ask_srs

    def get_current_bid(self, symbols):
        if symbols is None or len(symbols) == 0:
            stack = "".join(traceback.format_stack())
            logger.error(f"symbol is mandatory to get current bid\n{stack}")
            return None
        if isinstance(symbols, str):
            symbols = [symbols]
        if self.back_test:
            if len(symbols) == 1:
                df = self.__download(length=1, symbol=symbols[0], frame=self.mt5_frame, index=self._step_index - 1)
            else:
                df = pd.DataFrame()
                for symbol in symbols:
                    symbol_tick = self.__download(length=1, symbol=symbol, frame=self.mt5_frame, index=self._step_index - 1)
                    symbol_tick.index = [symbol]
                    df = pd.concat(df, symbol_tick)
            ohlc_columns = self.get_ohlc_columns()
            open_column = ohlc_columns["Open"]
            low_column = ohlc_columns["Low"]
            bid_srs = random.uniform(df[low_column].iloc[0], df[open_column].iloc[0])
            return bid_srs
        else:
            bid_values = {}
            for symbol in symbols:
                bid_values[symbol] = [self.__get_attr_from_info(symbol, "bid")]
            bid_srs = pd.DataFrame.from_dict(bid_values).iloc[0]
        if len(symbols) == 1:
            bid_srs = bid_srs[symbols[0]]
        return bid_srs

    def get_current_spread(self, symbols):
        if symbols is None or len(symbols) == 0:
            stack = "".join(traceback.format_stack())
            logger.error(f"symbol is mandatory to get current spread\n{stack}")
            return None
        if isinstance(symbols, str):
            symbols = [symbols]
        if self.back_test:
            df = pd.DataFrame()
            for symbol in symbols:
                symbol_tick = self.__download(length=1, symbol=symbol, frame=self.mt5_frame, index=self._step_index - 1)
                symbol_tick.index = [symbol]
                df = pd.concat(df, symbol_tick)
            spread_srs = df["spread"].iloc[0]
        else:
            spread_values = {}
            for symbol in symbols:
                spread_values[symbol] = [self.__get_attr_from_info(symbol, "spread")]
            spread_srs = pd.DataFrame.from_dict(spread_values).iloc[0]
        if len(symbols) == 1:
            spread_srs = spread_srs[symbols[0]]
        return spread_srs

    def get_unit_size(self, symbol: str) -> float:
        info = mt5.symbol_info(symbol)
        if info is None:
            raise ValueError(f"Symbol not found: {symbol}")
        point = info.point
        return point

    def get_symbols(self):
        symbols_info = mt5.symbols_get()
        symbols = [info.name for info in symbols_info]
        return symbols

    def __check_params(self, buy_order: bool, rate: float, tp=None, sl=None):
        if buy_order:
            if tp is not None:
                if rate >= tp:
                    error_msg = "tp should be higher than price for buy order"
                    logger.error(error_msg)
                    return False, error_msg
            if sl is not None:
                if rate <= sl:
                    error_msg = "sl should be lower than price for buy order"
                    logger.error(error_msg)
                    return False, error_msg
        else:
            if tp is not None:
                if rate <= tp:
                    error_msg = "tp should be lower than price for sell order"
                    logger.error(error_msg)
                    return False, error_msg
            if sl is not None:
                if rate >= sl:
                    error_msg = "sl should be higher than price for sell order"
                    logger.error(error_msg)
                    return False, error_msg
        return True, "success"

    def _market_sell(self, symbol, price, volume, tp=None, sl=None, *args, **kwargs):
        suc, msg = self.__check_params(False, price, tp, sl)
        if suc is False:
            return False, msg

        try:
            order_request = OrderRequest(symbol=symbol, price=price, volume=volume, tp=tp, sl=sl)
        except Exception as e:
            return False, str(e)

        if self.__ignore_order is False:
            request = self.__generate_common_request(
                action=mt5.TRADE_ACTION_DEAL,
                symbol=order_request.symbol,
                _type=mt5.ORDER_TYPE_SELL,
                vol=order_request.volume,
                price=order_request.price,
                dev=20,
                sl=order_request.sl,
                tp=order_request.tp,
                magic=self._request_magic(),
            )
            order_suc, result = self.__request_order(request)
            if order_suc:
                return True, result.order
            else:
                return False, result
        else:
            return True, numpy.random.randint(100, 100000)

    def _sell_limit(self, symbol, price, volume, tp=None, sl=None, order_number=None, expiration=None, *args, **kwargs):
        suc, msg = self.__check_params(False, price, tp, sl)
        if suc is False:
            return False, msg
        try:
            order_request = OrderRequest(symbol=symbol, price=price, volume=volume, tp=tp, sl=sl)
        except Exception as e:
            return False, str(e)

        if self.__ignore_order is False:
            request = self.__generate_common_request(
                action=mt5.TRADE_ACTION_PENDING,
                symbol=order_request.symbol,
                _type=mt5.ORDER_TYPE_SELL_LIMIT,
                vol=order_request.volume,
                price=order_request.price,
                dev=20,
                sl=order_request.sl,
                tp=order_request.tp,
                # Without a client magic this stays as before: the per-order number goes in `order`, magic stays 0.
                magic=self._request_magic(),
                order=order_number if self.magic is None else None,
                expiration=expiration,
            )
            order_suc, result = self.__request_order(request)
            if order_suc:
                return True, result.order
            else:
                return False, result
        else:
            return True, numpy.random.randint(100, 100000)

    def _sell_stop(self, symbol, price, volume, tp, sl, order_number=None, expiration=None, *args, **kwargs):
        suc, msg = self.__check_params(False, price, tp, sl)
        if suc is False:
            return False, msg
        try:
            order_request = OrderRequest(symbol=symbol, price=price, volume=volume, tp=tp, sl=sl)
        except Exception as e:
            return False, str(e)

        if self.__ignore_order is False:
            request = self.__generate_common_request(
                action=mt5.TRADE_ACTION_PENDING,
                symbol=order_request.symbol,
                _type=mt5.ORDER_TYPE_SELL_STOP,
                vol=order_request.volume,
                price=order_request.price,
                dev=20,
                sl=order_request.sl,
                tp=order_request.tp,
                magic=self._request_magic(order_number),
                expiration=expiration,
            )
            order_suc, result = self.__request_order(request)
            if order_suc:
                return True, result.order
            else:
                return False, result
        else:
            return True, numpy.random.randint(100, 100000)

    def _buy_to_close(self, symbol, price, volume, result, *args, **kwargs):
        try:
            order_request = CloseRequest(symbol=symbol, price=price, volume=volume, position=result)
        except Exception as e:
            return False, str(e)

        if self.__ignore_order is False:
            if result is not None:
                request = self.__generate_common_request(
                    action=mt5.TRADE_ACTION_DEAL,
                    symbol=order_request.symbol,
                    _type=mt5.ORDER_TYPE_BUY,
                    vol=order_request.volume,
                    price=order_request.price,
                    dev=20,
                    position=order_request.position,
                    magic=self._request_magic(),
                )
                order_suc, order_result = self.__request_order(request=request)
                if order_suc:
                    return order_result
                elif isinstance(order_result, OrderStateUnknown):
                    # may have been closed: let close_position report it instead of a plain failure
                    return order_result
                else:
                    return False
            else:
                return False
        else:
            return True

    def _market_buy(self, symbol, price, volume, tp=None, sl=None, *args, **kwargs):
        suc, msg = self.__check_params(True, price, tp, sl)
        if suc is False:
            return False, msg
        try:
            order_request = OrderRequest(symbol=symbol, price=price, volume=volume, tp=tp, sl=sl)
        except Exception as e:
            return False, str(e)

        if self.__ignore_order is False:
            request = self.__generate_common_request(
                action=mt5.TRADE_ACTION_DEAL,
                symbol=order_request.symbol,
                _type=mt5.ORDER_TYPE_BUY,
                vol=order_request.volume,
                price=order_request.price,
                dev=20,
                sl=order_request.sl,
                tp=order_request.tp,
                magic=self._request_magic(),
            )
            order_suc, result = self.__request_order(request)
            if order_suc:
                return True, result.order
            else:
                return False, result
        else:
            return True, numpy.random.randint(100, 100000)

    def _buy_limit(self, symbol, price, volume, tp=None, sl=None, order_number=None, expiration=None, *args, **kwargs):
        suc, msg = self.__check_params(True, price, tp, sl)
        if suc is False:
            return False, msg
        # validate order request parameters
        try:
            order_request = OrderRequest(symbol=symbol, price=price, volume=volume, tp=tp, sl=sl)
        except Exception as e:
            return False, str(e)

        if self.__ignore_order is False:
            request = self.__generate_common_request(
                action=mt5.TRADE_ACTION_PENDING,
                symbol=order_request.symbol,
                _type=mt5.ORDER_TYPE_BUY_LIMIT,
                vol=order_request.volume,
                price=order_request.price,
                dev=20,
                sl=order_request.sl,
                tp=order_request.tp,
                magic=self._request_magic(order_number),
                expiration=expiration,
            )
            order_suc, result = self.__request_order(request)
            if order_suc:
                return True, result.order
            else:
                return False, result
        else:
            return True, numpy.random.randint(100, 100000)

    def _buy_stop(self, symbol, price, volume, tp, sl, order_number=None, expiration=None, *args, **kwargs):
        suc, msg = self.__check_params(True, price, tp, sl)
        if suc is False:
            return False, msg
        # validate order request parameters
        try:
            order_request = OrderRequest(symbol=symbol, price=price, volume=volume, tp=tp, sl=sl)
        except Exception as e:
            return False, str(e)

        if self.__ignore_order is False:
            request = self.__generate_common_request(
                action=mt5.TRADE_ACTION_PENDING,
                symbol=order_request.symbol,
                _type=mt5.ORDER_TYPE_BUY_STOP,
                vol=order_request.volume,
                price=order_request.price,
                dev=20,
                sl=order_request.sl,
                tp=order_request.tp,
                magic=self._request_magic(order_number),
                expiration=expiration,
            )
            order_suc, result = self.__request_order(request)
            if order_suc:
                return True, result.order
            else:
                return False, result
        else:
            return True, numpy.random.randint(100, 100000)

    def _sell_to_close(self, symbol, price, volume, result, *args, **kwargs):
        try:
            order_request = CloseRequest(symbol=symbol, price=price, volume=volume, position=result)
        except Exception as e:
            return False
        if self.__ignore_order is False:
            if result is not None:
                request = self.__generate_common_request(
                    action=mt5.TRADE_ACTION_DEAL,
                    symbol=order_request.symbol,
                    _type=mt5.ORDER_TYPE_SELL,
                    vol=order_request.volume,
                    price=order_request.price,
                    dev=20,
                    position=order_request.position,
                    magic=self._request_magic(),
                )
                order_suc, result = self.__request_order(request=request)
                if order_suc:
                    return result
                elif isinstance(result, OrderStateUnknown):
                    # may have been closed: let close_position report it instead of a plain failure
                    return result
                else:
                    return False
            else:
                return False
        else:
            return True

    def _check_position(self, position: Position, **kwargs):
        if self.__ignore_order:
            return super()._check_position(position, **kwargs)
        else:
            position_id = position.result
            deals = mt5.history_deals_get(position=position_id)
            if deals is None:
                return None
            if len(deals) > 1:
                # if the deals has 2 length, it would have closed result
                for deal in deals:
                    entry_type = deal.entry
                    if entry_type == mt5.DEAL_ENTRY_IN:
                        continue
                    if entry_type == mt5.DEAL_ENTRY_OUT:
                        return deal.price
                    logger.warning(f"{entry_type} is not handled correctly in finance_client")
                    return deal.price
            elif len(deals) == 0:
                logger.error("the specified position is not stored in mt5 client.")
                return None
            else:
                return None

    def __generate_file_name(self, symbol, frame):
        if frame in self.AVAILABLE_FRAMES_STR:
            frame_str = self.AVAILABLE_FRAMES_STR[frame]
        elif type(frame) == int:
            if frame > 16384 * 3:
                frame_str = self.AVAILABLE_FRAMES_STR[Frame.MO1]
            elif frame > 16384 * 2:
                weeks = frame - 16384 * 2
                frame_minutes = Frame.W1 * weeks
                frame_str = self.AVAILABLE_FRAMES_STR[frame_minutes]
            elif frame > 16384:
                hours = frame - 16384
                frame_minutes = Frame.H1 * hours
                frame_str = self.AVAILABLE_FRAMES_STR[frame_minutes]
        return f"mt5_{symbol}_{frame_str}.csv"

    def __download_entire(self, symbol, frame):
        existing_rate_df = None
        file_name = self.__generate_file_name(symbol, frame)
        existing_rate_df = read_csv(self.__get_provider_string(), file_name, ["time"])

        MAX_LENGTH = 12 * 24 * 345  # not accurate, may depend on server

        if existing_rate_df is None:
            interval = MAX_LENGTH
        else:
            latest_frame_timestamp = existing_rate_df["time"].iloc[-1]
            current_time = datetime.datetime.now(tz=datetime.timezone.utc)
            delta = current_time - latest_frame_timestamp
            total_seconds = delta.total_seconds()
            if (total_seconds / (60 * 60 * 24 * 7)) >= 1:
                total_seconds = total_seconds * 5 / 7  # remove sat,sun
            interval = int((total_seconds / 60) / frame)

        if interval > 0:
            start_index = 0
            if interval > MAX_LENGTH:
                interval = MAX_LENGTH
                logger.warning("data may have vacant")

            rates = mt5.copy_rates_from_pos(symbol, frame, start_index, interval)
            new_rates = rates

            while new_rates is not None:
                interval = len(new_rates)
                start_index += interval
                new_rates = mt5.copy_rates_from_pos(symbol, frame, start_index, interval)
                if new_rates is not None:
                    rates = numpy.concatenate([new_rates, rates])
                else:
                    break
            rate_df = pd.DataFrame(rates)
            rate_df["time"] = pd.to_datetime(rate_df["time"], unit="s", utc=True)

            if existing_rate_df is not None:
                rate_df = pd.concat([existing_rate_df, rate_df])

            rate_df = rate_df.sort_values("time")
            rate_df = rate_df.drop_duplicates(keep="last", subset="time")

            write_df_to_csv(
                rate_df,
                self.__get_provider_string(),
                file_name,
                panda_option={"mode": "w", "index": False, "header": True},
            )
            rate_df.set_index("time", inplace=True)
            return rate_df
        else:
            logger.info(f"no new data found for {symbol}")
            return existing_rate_df

    def __download(self, length, symbol, frame, index=None):
        if index is None:
            if self.back_test:
                # simu index will be reduced by get_ohlc_from_client
                start_index = self._step_index
            else:
                start_index = 0
        else:
            start_index = index
        _length = None

        if self.auto_index and length == 1:
            _length = length
            length += 1

        # save data when mode is back test
        # if length is less than stored length - step_index. Then update time fit logic
        rates = mt5.copy_rates_from_pos(symbol, frame, start_index, length)
        df_rates = pd.DataFrame(rates)
        if len(df_rates) > 0:
            df_rates["time"] = pd.to_datetime(df_rates["time"], unit="s", utc=True)
            # df_rates = df_rates.set_index('time')

            # MT5 index based on current time. So we need to update the index based on past time.
            if self.back_test and self.auto_index:
                if self.__next_time is None:
                    self.__next_time = df_rates["time"].iloc[1]
                    logger.debug(f"auto index: initialized with {df_rates['time'].iloc[0]}")
                else:
                    current_time = df_rates["time"].iloc[0]
                    if current_time == self.__next_time:
                        logger.debug(f"auto index: index is ongoing on {current_time}")
                        self.__next_time = df_rates["time"].iloc[1]
                    elif current_time > self.__next_time:
                        logger.debug(f"auto index: {current_time} > {self.__next_time}. may time past.")
                        candidate = self._step_index
                        while current_time != self.__next_time:
                            candidate += 1
                            rates = mt5.copy_rates_from_pos(symbol, frame, candidate, length)
                            df_rates = pd.DataFrame(rates)
                            df_rates["time"] = pd.to_datetime(df_rates["time"], unit="s", utc=True)
                            current_time = df_rates["time"].iloc[0]
                        self._step_index = candidate

                        logger.debug(f"auto index: fixed to {current_time}")
                        self.__next_time = df_rates["time"].iloc[1]
                        # to avoid infinite loop, don't call oneself
                    else:
                        logger.debug(f"auto index: {current_time} < {self.__next_time} somehow.")
                        candidate = self._step_index
                        while current_time != self.__next_time:
                            candidate = candidate - 1
                            rates = mt5.copy_rates_from_pos(symbol, frame, candidate, length)
                            df_rates = pd.DataFrame(rates)
                            df_rates["time"] = pd.to_datetime(df_rates["time"], unit="s", utc=True)
                            current_time = df_rates["time"].iloc[0]
                        self._step_index = candidate

                        logger.debug(f"auto index: fixed to {current_time}")
                        self.__next_time = df_rates["time"].iloc[1]

            df_rates.set_index("time", inplace=True)
            if self.auto_index and _length is not None:
                return df_rates.iloc[:length]
        return df_rates

    def __get_ohlc(self, length, symbols, frame, columns=None, index=None, grouped_by_symbol=True):
        if frame is None:
            frame = self.mt5_frame
        if frame != self.mt5_frame:
            if frame in self.AVAILABLE_FRAMES:
                frame = self.AVAILABLE_FRAMES[frame]

        if length is None or length == slice(None):
            download_func = self.__download_entire
            kwargs = {"frame": frame}
        elif length > 0:
            download_func = self.__download
            kwargs = {"length": length, "frame": frame, "index": index}
        DFS = {}
        df = pd.DataFrame()
        if isinstance(symbols, str):
            symbols = [symbols]
        for symbol in symbols:
            temp_df = download_func(symbol=symbol, **kwargs)
            if columns is not None:
                temp_df = temp_df[columns]
            DFS[symbol] = temp_df
        if len(DFS) > 0:
            df = pd.concat(DFS.values(), axis=1, keys=DFS.keys())
        if len(symbols) > 1:
            if grouped_by_symbol is False:
                df.columns = df.columns.swaplevel(0, 1)
        elif len(symbols) == 1:
            df = df[symbols[0]]
        return df

    def _get_ohlc_from_client(self, length=None, symbols=slice(None), frame: int = None, columns=None, index=None, grouped_by_symbol=True):
        if symbols is None or symbols == slice(None) or len(symbols) == 0:
            logger.error(f"symbols are mandatory to get_ohlc: {symbols}")
            return pd.DataFrame()
        df_rates = self.__get_ohlc(length, symbols, frame, columns, index, grouped_by_symbol)
        if self.auto_index:
            if len(df_rates) > 0:
                self._step_index = self._step_index - 1
            else:
                logger.error(f"auto index is not applied for {length}, {symbols}, {frame}, {columns}, {index}, {grouped_by_symbol}")
        return df_rates

    def update_order(self, order_id, price, tp=None, sl=None):
        if self.__ignore_order is False:
            orders = mt5.orders_get()
            for order in orders:
                ordered_ticket_id = int(order_id)
                if order.ticket == ordered_ticket_id:
                    request = {"action": mt5.TRADE_ACTION_MODIFY, "price": float(price), "order": ordered_ticket_id}
                    if tp is not None:
                        request["tp"] = float(tp)
                    if sl is not None:
                        request["sl"] = float(sl)
                    suc, _ = self.__request_order(request)
                    return suc
            return False
        else:
            return True

    def cancel_order(self, position: Union[int, Position]):
        if isinstance(position, Position):
            id = position.result
        elif hasattr(position, "order"):
            id = position.order
        else:
            id = position

        try:
            id = int(id)
        except Exception:
            logger.error(f"invalid order id is specified: {position}")
            return False
        if self.__ignore_order is False:
            request = {"action": mt5.TRADE_ACTION_REMOVE, "order": id}
            suc, _ = self.__request_order(request)
            if suc:
                super().cancel_order(id)
            return suc
        else:
            logger.warning("pending order is not available on backtest and simulator")
            return super().cancel_order(id)

    # Maps a raw MT5 pending-order type to our (ORDER_TYPE, POSITION_SIDE) pair.
    # Stop-limit variants aren't placed by this client (see _buy_limit/_sell_limit/
    # _buy_stop/_sell_stop) so they're intentionally left unmapped.
    _MT5_ORDER_TYPE_MAP = {
        mt5.ORDER_TYPE_BUY_LIMIT: (ORDER_TYPE.limit, POSITION_SIDE.long),
        mt5.ORDER_TYPE_SELL_LIMIT: (ORDER_TYPE.limit, POSITION_SIDE.short),
        mt5.ORDER_TYPE_BUY_STOP: (ORDER_TYPE.stop, POSITION_SIDE.long),
        mt5.ORDER_TYPE_SELL_STOP: (ORDER_TYPE.stop, POSITION_SIDE.short),
    }

    _OWNERSHIP_LOOKBACK_DAYS = 30
    _last_server_utc_offset = None  # shared by all clients in the process

    def _server_utc_offset(self, symbol: str) -> datetime.timedelta:
        # MT5 times are broker-server wall clock packed into an epoch (OANDA runs
        # UTC+2/+3). Infer the offset from a fresh tick. Over the weekend ticks are
        # stale, so fall back to the last offset inferred in this process (0 only if
        # none has been seen yet).
        try:
            tick = mt5.symbol_info_tick(symbol)
            diff = float(tick.time) - datetime.datetime.now(tz=datetime.timezone.utc).timestamp()
            hours = round(diff / 3600)
            if -12 <= hours <= 14 and abs(diff - hours * 3600) < 300:
                MT5Client._last_server_utc_offset = datetime.timedelta(hours=hours)
                return MT5Client._last_server_utc_offset
        except Exception:
            pass
        return MT5Client._last_server_utc_offset or datetime.timedelta(0)

    def get_recent_closed_trades(self, hours: float = 24.0) -> list:
        """This client's positions closed within the last *hours* (live only).

        A position belongs to this client if any of its deals carries our
        comment (user_name); exits closed by TP/SL carry the broker's comment
        ("[sl 109.100]"), so ownership is matched per position, not per deal.
        Read-only: uses the existing terminal connection and never shuts it down.

        Returns:
            list[dict]: oldest first, each with position_id, symbol, side ("LONG"/
            "SHORT"), entry_price, exit_price, profit, closed_by ("sl"/"tp"/
            "manual_or_agent"), closed_at (ISO, UTC).
        """
        if self.back_test:
            return []
        now = datetime.datetime.now(tz=datetime.timezone.utc)
        try:
            deals = mt5.history_deals_get(
                now - datetime.timedelta(days=self._OWNERSHIP_LOOKBACK_DAYS), now + datetime.timedelta(days=1)
            ) or []
        except Exception:
            logger.exception("get_recent_closed_trades: history_deals_get failed")
            return []
        owned = {d.position_id for d in deals if self._is_own(d)}
        entries = {d.position_id: d for d in deals if d.entry == 0 and d.position_id in owned}
        offsets = {}
        result = []
        for d in deals:
            if d.entry == 0 or d.position_id not in owned:
                continue
            if d.symbol not in offsets:
                offsets[d.symbol] = self._server_utc_offset(d.symbol)
            closed_at = datetime.datetime.fromtimestamp(d.time, tz=datetime.timezone.utc) - offsets[d.symbol]
            if closed_at < now - datetime.timedelta(hours=hours):
                continue
            comment = (d.comment or "").lower()
            closed_by = "sl" if comment.startswith("[sl") else "tp" if comment.startswith("[tp") else "manual_or_agent"
            entry = entries.get(d.position_id)
            result.append({
                "position_id": str(d.position_id),
                "symbol": d.symbol,
                "side": "LONG" if d.type == mt5.DEAL_TYPE_SELL else "SHORT",
                "entry_price": entry.price if entry is not None else None,
                "exit_price": d.price,
                "profit": d.profit,
                "closed_by": closed_by,
                "closed_at": closed_at.isoformat(timespec="minutes"),
            })
        result.sort(key=lambda t: t["closed_at"])
        return result

    def get_orders(self):
        if self.__ignore_order:
            return super().get_orders()
        else:
            mt5_orders = mt5.orders_get()
            if mt5_orders is None:
                logger.warning("mt5.orders_get() returned None — error: %s. Falling back to cached orders.", mt5.last_error())
                return super().get_orders()
            living_orders = []
            for m_order in mt5_orders:
                if not self._is_own(m_order):
                    continue
                ticket_id = str(m_order.ticket)
                if ticket_id in self._open_orders:
                    living_orders.append(self._open_orders[ticket_id])
                    continue
                # Not in our in-memory cache — either placed by a previous
                # process instance (this client never persists _open_orders
                # across restarts) or otherwise untracked. Reconcile it
                # directly from the broker so a restart doesn't lose
                # visibility into a still-pending order.
                mapped = self._MT5_ORDER_TYPE_MAP.get(m_order.type)
                if mapped is None:
                    logger.debug("get_orders: skipping unsupported broker order type %s for ticket %s", m_order.type, ticket_id)
                    continue
                order_type, position_side = mapped
                symbol_info = mt5.symbol_info(m_order.symbol)
                trade_unit = symbol_info.trade_contract_size if symbol_info is not None else 1
                order = Order(
                    order_type,
                    position_side,
                    m_order.symbol,
                    m_order.price_open,
                    m_order.volume_current,
                    trade_unit=trade_unit,
                    leverage=self.leverage,
                    tp=None if m_order.tp == 0.0 else m_order.tp,
                    sl=None if m_order.sl == 0.0 else m_order.sl,
                    id=ticket_id,
                    magic_number=m_order.magic,
                )
                order.created = datetime.datetime.fromtimestamp(m_order.time_setup, tz=datetime.timezone.utc)
                self._open_orders[ticket_id] = order
                living_orders.append(order)
            return living_orders

    _position_sync_lock = threading.Lock()

    def _update_client_positions(self, actual_positions):
        # get_positions() starts one of these threads per call; two running at
        # once both saw a new broker position as missing locally and both
        # inserted it -> "UNIQUE constraint failed: position.id" (~360 thread
        # tracebacks/day in the multi-agent process). Serialize the sync.
        with self._position_sync_lock:
            self._sync_positions(actual_positions=actual_positions)

    @property
    def simulates_order_fills(self) -> bool:
        # Live: the broker fills orders and hits TP/SL; get_orders/get_positions
        # reconcile from MT5. Simulating fills locally as well re-"filled" a
        # still-pending order on every OHLC fetch (reconciliation kept re-adding
        # it), deducting its margin each time — budget went 100000 -> -800656.
        return bool(self.back_test)

    def get_free_margin(self) -> float:
        """Budget cap minus margin held by this client's own open positions,
        never more than the account's actual free margin (live only)."""
        if self.back_test:
            return super().get_free_margin()
        try:
            used = 0.0
            for p in self._own_live_positions():
                order_type = mt5.ORDER_TYPE_BUY if p.type == mt5.POSITION_TYPE_BUY else mt5.ORDER_TYPE_SELL
                margin = mt5.order_calc_margin(order_type, p.symbol, p.volume, p.price_open)
                used += float(margin or 0.0)
            free = self._budget_cap - used
            account = mt5.account_info()
            if account is not None:
                free = min(free, float(account.margin_free))
            return free
        except Exception:
            logger.exception("get_free_margin failed; falling back to local account value")
            return super().get_free_margin()

    def _own_live_positions(self):
        return [
            p for p in (mt5.positions_get() or [])
            if self._is_own(p)
        ]

    def get_equity(self) -> float:
        """Live: budget cap plus unrealized PnL of this client's own positions,
        never more than the account's actual equity. The local account value
        drifts live (broker-side TP/SL closes never return margin locally)."""
        if self.back_test:
            return super().get_equity()
        try:
            pnl = sum(float(p.profit) for p in self._own_live_positions())
            equity = self._budget_cap + pnl
            account = mt5.account_info()
            if account is not None:
                equity = min(equity, float(account.equity))
            return equity
        except Exception:
            logger.exception("get_equity failed; falling back to local account value")
            return super().get_equity()

    def get_balance(self) -> float:
        if self.back_test:
            return super().get_balance()
        account = mt5.account_info()
        if account is None:
            return super().get_balance()
        return min(self._budget_cap, float(account.balance))

    def _orders_filled_into(self, m_position) -> list:
        """Ids of cached limit/stop orders (self._open_orders) that turned into *m_position*.

        MT5 gives a position the ticket of the order that opened it as `identifier`, and the
        position keeps the order's magic. The per-order magic only identifies an order when the
        client has no magic of its own (with a client magic every order carries the same value).
        """
        identifier = getattr(m_position, "identifier", None)
        filled = []
        for order in self._open_orders.values():
            if order.symbol != m_position.symbol:
                continue
            if identifier is not None and str(identifier) == str(order.id):
                filled.append(order.id)
            elif self.magic is None and order.magic_number and order.magic_number == m_position.magic:
                filled.append(order.id)
        return filled

    def get_positions(self, symbols: Union[str, List[str]] = None):
        if self.__ignore_order:
            return super().get_positions(symbols=symbols)
        else:
            mt5_positions = mt5.positions_get()
            logger.debug("mt5.positions_get() returned: %s (type=%s)", mt5_positions, type(mt5_positions).__name__)
            positions = []
            positions_by_order = []
            if mt5_positions is None:
                logger.warning("mt5.positions_get() returned None — error: %s. Falling back to cached positions.", mt5.last_error())
                return super().get_positions(symbols=symbols)
            # convert mt5 position to client position
            if symbols is not None:
                if isinstance(symbols, str):
                    symbols = [symbols]
            for m_position in mt5_positions:
                if not self._is_own(m_position):
                    continue
                if symbols is not None and m_position.symbol not in symbols:
                    continue
                positions_by_order.extend(self._orders_filled_into(m_position))
                position_side = 1 if mt5.POSITION_TYPE_BUY == m_position.type else -1
                symbol = m_position.symbol
                position_price = m_position.price_open
                volume = m_position.volume
                symbol_info = mt5.symbol_info(symbol)
                trade_unit = symbol_info.trade_contract_size if symbol_info is not None else 1
                tp = None if m_position.tp == 0.0 else m_position.tp
                sl = None if m_position.sl == 0.0 else m_position.sl
                time_index = datetime.datetime.fromtimestamp(m_position.time)
                id = m_position.ticket
                p = Position(
                    position_side=position_side,
                    symbol=symbol,
                    price=position_price,
                    volume=volume,
                    tp=tp,
                    sl=sl,
                    trade_unit=trade_unit,
                    leverage=self.leverage,
                    time_index=time_index,
                    id=id,
                )
                positions.append(p)

            t = threading.Thread(target=self._update_client_positions, args=(positions,), daemon=True)
            t.start()
            if len(positions_by_order) > 0:
                for order_id in set(positions_by_order):
                    self._open_orders.pop(order_id, None)
            return positions

    def update_position(self, position: Union[int, Position], tp: float = None, sl: float = None):
        if tp is None and sl is None:
            logger.error("update position require tp or sl")
            return False
        if isinstance(position, Position):
            position = position.result
        if self.__ignore_order is False:
            if hasattr(position, "order"):
                position = position.order
            # TRADE_ACTION_SLTP treats an omitted sl/tp as 0 (= remove it), so a
            # SL-only update would silently wipe an existing TP. Fill whichever
            # side wasn't given from the live position so it stays unchanged.
            live = mt5.positions_get(ticket=int(position))
            if not live:
                logger.error(f"position {position} is not found on MT5.")
                return False
            live = live[0]
            request = {
                "action": mt5.TRADE_ACTION_SLTP,
                "position": int(position),
                "symbol": live.symbol,
                "sl": float(sl) if sl is not None else float(live.sl),
                "tp": float(tp) if tp is not None else float(live.tp),
            }
            suc, detail = self.__request_order(request)
            if not suc:
                logger.error(f"update_position {position} rejected: {detail}")
                return False
            try:
                super().update_position(position, tp=tp, sl=sl)
            except Exception:
                # broker side already succeeded; local storage sync is best-effort
                logger.exception(f"local storage sync failed after update_position {position}")
            return True
        else:
            super().update_position(position, tp=tp, sl=sl)
            return True

    def get_ohlc_columns(self, symbol: str = slice(None), out_type="dict", ignore=None) -> dict:
        ohlc_columns = {
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Volume": "tick_volume",
            "Spread": "spread",
            "Time": "time",
        }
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

    def get_current_datetime(self):
        if self.back_test:
            df = self.__get_ohlc(1, "USDJPY", self.mt5_frame, index=self._step_index - 1, grouped_by_symbol=True)
            date = df.index[-1].to_pydatetime()
            return date
        else:
            return super().get_current_datetime()

    def __len__(self):
        if self.frame in self.LAST_IDX:
            return self.LAST_IDX[self.frame]
        else:
            MAX_LENGTH = 12 * 24 * 345
            return MAX_LENGTH
            return MAX_LENGTH
