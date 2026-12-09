"""Offline stand-in for the MetaTrader5 package (helper for the mt5_* offline tests, not a test itself).

install() must run before finance_client.mt5.client is imported. If MetaTrader5 is not loaded yet,
it registers a module with the real numeric constants used by MT5Client and MagicMocks for
everything else, so no test can reach a terminal (and the account it is logged in to).

FakeBroker is a tiny in-memory MT5 account to patch in for finance_client.mt5.client.mt5:
order_send() follows a script of outcomes, and orders/history/positions reflect what was executed.
"""

import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

CONSTANTS = {
    "POSITION_TYPE_BUY": 0,
    "POSITION_TYPE_SELL": 1,
    "ORDER_TYPE_BUY": 0,
    "ORDER_TYPE_SELL": 1,
    "ORDER_TYPE_BUY_LIMIT": 2,
    "ORDER_TYPE_SELL_LIMIT": 3,
    "ORDER_TYPE_BUY_STOP": 4,
    "ORDER_TYPE_SELL_STOP": 5,
    "ORDER_STATE_STARTED": 0,
    "ORDER_STATE_PLACED": 1,
    "ORDER_STATE_CANCELED": 2,
    "ORDER_STATE_PARTIAL": 3,
    "ORDER_STATE_FILLED": 4,
    "ORDER_STATE_REJECTED": 5,
    "ORDER_STATE_EXPIRED": 6,
    "ORDER_REASON_CLIENT": 0,
    "ORDER_REASON_MOBILE": 1,
    "ORDER_REASON_WEB": 2,
    "ORDER_REASON_EXPERT": 3,
    "ORDER_FILLING_IOC": 1,
    "ORDER_TIME_GTC": 0,
    "ORDER_TIME_SPECIFIED": 2,
    "DEAL_TYPE_BUY": 0,
    "DEAL_TYPE_SELL": 1,
    "DEAL_ENTRY_IN": 0,
    "DEAL_ENTRY_OUT": 1,
    "TRADE_ACTION_DEAL": 1,
    "TRADE_ACTION_PENDING": 5,
    "TRADE_ACTION_SLTP": 6,
    "TRADE_ACTION_MODIFY": 7,
    "TRADE_ACTION_REMOVE": 8,
    "TRADE_RETCODE_REQUOTE": 10004,
    "TRADE_RETCODE_REJECT": 10006,
    "TRADE_RETCODE_PLACED": 10008,
    "TRADE_RETCODE_DONE": 10009,
    "TRADE_RETCODE_DONE_PARTIAL": 10010,
    "TRADE_RETCODE_CANCEL": 10007,
    "TRADE_RETCODE_ERROR": 10011,
    "TRADE_RETCODE_TIMEOUT": 10012,
    "TRADE_RETCODE_INVALID_STOPS": 10016,
    "TRADE_RETCODE_MARKET_CLOSED": 10018,
    "TRADE_RETCODE_NO_MONEY": 10019,
    "TRADE_RETCODE_PRICE_CHANGED": 10020,
    "TRADE_RETCODE_ORDER_CHANGED": 10023,
    "TRADE_RETCODE_TOO_MANY_REQUESTS": 10024,
    "TRADE_RETCODE_LOCKED": 10028,
    "TRADE_RETCODE_CONNECTION": 10031,
}


def install():
    if "MetaTrader5" in sys.modules:
        return sys.modules["MetaTrader5"]
    stub = types.ModuleType("MetaTrader5")
    for name, value in CONSTANTS.items():
        setattr(stub, name, value)
    fallback = MagicMock(name="MetaTrader5-stub")
    stub.__getattr__ = lambda name: getattr(fallback, name)
    stub.__version__ = "stub"
    sys.modules["MetaTrader5"] = stub
    return stub


class FakeBroker(SimpleNamespace):
    """Scripted order_send outcomes:
    "done"                 execute, reply DONE (PLACED for pending orders)
    "timeout_executed"     execute, but reply TIMEOUT with order=0
    "timeout"              don't execute, reply TIMEOUT with order=0
    "connection"           don't execute, reply CONNECTION with order=0
    "none_executed"        execute, but order_send returns None (the terminal didn't answer)
    "none"                 don't execute, order_send returns None
    "reject"               don't execute, reply REJECT with order=0
    (retcode, executed)    reply this retcode with order=0; execute first if executed is True
    (retcode, executed, True)
                           same, but the reply carries an order ticket (order != 0): the executed
                           order's ticket, or a ticket no order has when nothing was executed

    Orders carry position_id (0 for a pending order, the order's own ticket for an opening deal, the
    closed position's ticket for a close) and reason (ORDER_REASON_EXPERT, as for API orders), like MT5.
    """

    def __init__(self, script, symbol="USDJPY"):
        super().__init__(**CONSTANTS)
        self.script = list(script)
        self.symbol = symbol
        self.active = []  # pending orders
        self.history = []  # settled orders
        self.positions = {}  # ticket -> SimpleNamespace
        self.sent = []  # every request given to order_send
        self.executed = []  # requests the broker actually executed
        self.next_ticket = 5000
        self._fail_from_send = None  # see fail_queries_after_next_send()
        self.fail_queries = False
        self.appear_late = False  # an execution becomes visible only on the second look
        self.appear_on_look = None  # ...or only on this look (1-based); overrides appear_late
        self.connected = True  # terminal_info().connected
        self._disconnect_from_send = None  # see disconnect_after_next_send()
        self._hidden = []
        self._looks = 0
        self.__version__ = "fake"

    # --- trading -----------------------------------------------------------------------
    def order_send(self, request):
        self.sent.append(dict(request))
        outcome = self.script.pop(0) if self.script else "done"
        ticket = 0
        if isinstance(outcome, tuple):
            code, executed = outcome[:2]
            with_ticket = len(outcome) > 2 and outcome[2]
            if executed:
                ticket = self._execute(request)
            elif with_ticket:
                ticket = 900001  # a ticket the broker assigned but never shows in orders/history
            return SimpleNamespace(retcode=code, order=ticket if with_ticket else 0, comment=f"retcode {code}")
        if outcome == "reject":
            return SimpleNamespace(retcode=self.TRADE_RETCODE_REJECT, order=0, comment="Request rejected")
        if outcome in ("done", "timeout_executed", "none_executed"):
            ticket = self._execute(request)
        if outcome in ("none", "none_executed"):
            return None
        if outcome == "done":
            pending = request["action"] == self.TRADE_ACTION_PENDING
            code = self.TRADE_RETCODE_PLACED if pending else self.TRADE_RETCODE_DONE
            return SimpleNamespace(retcode=code, order=ticket, comment="Request executed")
        code = self.TRADE_RETCODE_CONNECTION if outcome == "connection" else self.TRADE_RETCODE_TIMEOUT
        return SimpleNamespace(retcode=code, order=0, comment="Request timeout" if code == self.TRADE_RETCODE_TIMEOUT else "No connection")

    def _execute(self, request):
        self.executed.append(dict(request))
        self.next_ticket += 1
        ticket = self.next_ticket
        action = request["action"]
        position_id = 0
        late = bool(self.appear_late or self.appear_on_look)
        if action == self.TRADE_ACTION_DEAL and request.get("position") is not None:
            position_id = request["position"]
            if late:
                self._hidden.append(lambda: self._reduce_position(request["position"], request["volume"]))
            else:
                self._reduce_position(request["position"], request["volume"])
            state = self.ORDER_STATE_FILLED
            target = self.history
        elif action == self.TRADE_ACTION_DEAL:
            position_id = ticket
            self.add_position(
                ticket,
                request["type"],
                request["volume"],
                magic=request.get("magic") or 0,
                comment=request.get("comment", ""),
                symbol=request["symbol"],
            )
            state = self.ORDER_STATE_FILLED
            target = self.history
        elif action == self.TRADE_ACTION_PENDING:
            state = self.ORDER_STATE_PLACED
            target = self.active
        else:  # modify / remove / sltp
            return 0
        order = self.make_order(
            ticket,
            request["type"],
            request["volume"],
            price=request.get("price"),
            magic=request.get("magic") or 0,  # MT5 stores a missing/None magic as 0
            comment=request.get("comment", ""),
            state=state,
            symbol=request.get("symbol", self.symbol),
            position_id=position_id,
            reason=self.ORDER_REASON_EXPERT,
        )
        if late:
            self._hidden.append(lambda: target.append(order))
        else:
            target.append(order)
        return ticket

    def _reduce_position(self, ticket, volume):
        pos = self.positions[ticket]
        pos.volume = round(pos.volume - volume, 8)
        if pos.volume <= 0:
            del self.positions[ticket]

    # --- queries -----------------------------------------------------------------------
    def fail_queries_after_next_send(self):
        """From the next order_send on, every account query returns None (MT5's error reply)."""
        self._fail_from_send = len(self.sent) + 1

    def disconnect_after_next_send(self):
        """From the next order_send on, terminal_info().connected is False (the lists still answer)."""
        self._disconnect_from_send = len(self.sent) + 1

    def terminal_info(self):
        disconnected = self._disconnect_from_send is not None and len(self.sent) >= self._disconnect_from_send
        return SimpleNamespace(connected=self.connected and not disconnected)

    def _query_failed(self):
        return self.fail_queries or (self._fail_from_send is not None and len(self.sent) >= self._fail_from_send)

    def _look(self):
        # with appear_late, executions (new orders, and position volume after a close) become visible from
        # the second look after the send; with appear_on_look=N, from the Nth
        if self._hidden and len(self.sent) > 0:
            self._looks += 1
            if self._looks >= (self.appear_on_look or 2):
                for show in self._hidden:
                    show()
                self._hidden = []

    def orders_get(self, symbol=None, ticket=None):
        if self._query_failed():
            return None
        self._look()
        return tuple(o for o in self.active if (symbol is None or o.symbol == symbol) and (ticket is None or o.ticket == ticket))

    def history_orders_get(self, date_from=None, date_to=None, **kwargs):
        if self._query_failed():
            return None
        return tuple(self.history)

    def positions_get(self, symbol=None, ticket=None):
        if self._query_failed():
            return None
        self._look()
        return tuple(p for p in self.positions.values() if (symbol is None or p.symbol == symbol) and (ticket is None or p.ticket == ticket))

    def symbol_info(self, symbol):
        return SimpleNamespace(volume_min=0.01, point=0.001, digits=3, trade_contract_size=100000)

    def last_error(self):
        return (-10005, "IPC timeout")

    # --- fixtures ----------------------------------------------------------------------
    def make_order(self, ticket, type_, volume, price=None, magic=0, comment="", state=None, symbol=None, position_id=None, reason=None):
        return SimpleNamespace(
            ticket=ticket,
            symbol=symbol or self.symbol,
            type=type_,
            volume_initial=volume,
            volume_current=volume,
            price_open=price if price is not None else 0.0,
            magic=magic,
            comment=comment,
            state=self.ORDER_STATE_PLACED if state is None else state,
            tp=0.0,
            sl=0.0,
            time_setup=0,
            # an opening order by default: filled market orders point at the position they opened
            position_id=(0 if type_ not in (self.ORDER_TYPE_BUY, self.ORDER_TYPE_SELL) else ticket) if position_id is None else position_id,
            reason=self.ORDER_REASON_EXPERT if reason is None else reason,
        )

    def add_position(self, ticket, type_, volume, magic=0, comment="", symbol=None, identifier=None):
        pos = SimpleNamespace(
            ticket=ticket,
            identifier=ticket if identifier is None else identifier,
            symbol=symbol or self.symbol,
            type=0 if type_ in (self.ORDER_TYPE_BUY, self.POSITION_TYPE_BUY) else 1,
            volume=volume,
            price_open=150.0,
            magic=magic,
            comment=comment,
            tp=0.0,
            sl=0.0,
            time=0,
            profit=0.0,
        )
        self.positions[ticket] = pos
        return pos
