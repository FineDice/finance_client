TRADE_DONE = 10000
TRADE_PARTIAL_DONE = 10001
# Common Trade Error
TRADE_ERROR = 0
# Server Errors
TRADE_CONTEXT_BUSY = 10010
TRADE_TOO_MANY_REQUESTS = 10011
TRADE_TIMEOUT = 10012
# Market Errors
TRADE_PRICE_CHANGED = 10100
TRADE_REJECT = 10101
# Client Errors
TRADE_NO_MONEY = 10200


class OrderStateUnknown(str):
    """Failure detail meaning "the order may or may not have been executed".

    Returned in place of the usual error string (e.g. the second value of
    ``open_trade()`` / ``ClosedResult.msg``) when a request failed with a reply
    that doesn't say whether it was executed (timeout, connection error, no
    reply, ...) and the account checks didn't find the execution. That is not
    proof it wasn't executed (it may show up later), so the request is NOT
    resent and can't be executed twice; it may also not have been executed at
    all. It is a ``str`` so existing callers that log
    or forward the message keep working; callers that care can check
    ``isinstance(detail, OrderStateUnknown)`` and reconcile from the broker
    (get_positions()/get_orders()) before retrying.
    """

    __slots__ = ()
