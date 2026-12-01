"""Fill the modification input of a listed stop or OCO sell order up to the confirmation screen. Nothing is submitted."""

# Pressed here: the "訂正" link of the order (it only opens the input screen) and the link to the confirmation
# screen, as in order_forms. Nothing is pressed on the confirmation screen. Its table of the order must match the
# listed order, and its table of changes must hold exactly the requested conditions.

from dataclasses import dataclass
from decimal import Decimal
import re

from selenium.common import exceptions
from selenium.webdriver.common.by import By

from .inquiry import InquiryError, read_orders
from .order_forms import (OrderFormError, _confirmation_rows, _date, _Form, _headings, _numbers, _on_confirmation, _one,
                          _plain, _price, _row, _verify_order_type, _verify_stop, _wait)
from .read_recovery import normalize

_HEADING = "注文訂正"
_CONFIRMATION = normalize("注文訂正(確認)")
_CHANGES = "訂正注文内容"
_SELL = "現物売"


@dataclass(frozen=True)
class PreparedModification:
    """A change which reached the confirmation screen and matched it. The browser stays there; nothing was changed."""

    order_id: str
    code: str
    order_type: str  # "逆指値注文" or "OCO注文"
    quantity: int  # shares not yet executed
    rows: dict  # the table of the order on the confirmation screen, label -> text, without spaces
    changes: dict  # the table of the new conditions, label -> text, without spaces


def _target(driver, order_id, order_type, timeout):
    """Return the listed sell order with this number and type, from the shown order inquiry."""
    try:
        orders = read_orders(driver, timeout)
    except InquiryError as error:
        raise OrderFormError(f"The order list could not be read: {error}") from None
    matching = [order for order in orders if order.order_id == order_id]
    if len(matching) != 1:
        raise OrderFormError("The order to modify is not listed exactly once")
    order = matching[0]
    if order.order_type != order_type or order.side != _SELL:
        raise OrderFormError(f"The order to modify is not a {order_type} on the {_SELL} side")
    if order.open_quantity <= 0:
        raise OrderFormError("The order has no open shares left to modify")
    # The new prices mean "at or below": an order which triggers upwards, or whose condition row could not be
    # read (direction None), may be a different one.
    if order.trigger_direction != "以下":
        raise OrderFormError("Only orders whose listed condition is read as a stop at or below a price are modified")
    return order


def _screen_rows(table):
    """Return the rows of the order shown on the modification screen: those with one heading and one value."""
    rows = []
    for row in table.find_elements(By.XPATH, "./tbody/tr"):
        labels, values = row.find_elements(By.XPATH, "./th"), row.find_elements(By.XPATH, "./td")
        if len(labels) == 1 and len(values) == 1:
            rows.append((normalize(labels[0].text), normalize(values[0].text)))
    return rows


def _open(driver, order, tab, timeout):
    """Press the "訂正" link of the order and check that the screen which opens is for that order."""
    # order.order_id holds digits only (checked before the list is read).
    links = driver.find_elements(
        By.XPATH, "//table[contains(@class,'seeds-complex-table')]/tbody/tr"
        f"[td[1]//a/p[normalize-space()='{order.order_id}']]/td//a[normalize-space()='訂正']")
    links = [link for link in links if link.is_displayed()]
    if len(links) != 1:
        raise OrderFormError("The modification link of the order is not unique")
    links[0].click()
    _wait(driver, lambda _: _HEADING in _headings(driver) and any(t.is_displayed() for t in driver.find_elements(By.ID, tab)),
          timeout, "The modification input of this order type was not shown")
    rows = _screen_rows(_one(driver, f"table#{tab}"))
    if not rows or rows[0][1] != order.order_type:
        raise OrderFormError("The modification screen is for another order type")
    for label, expected in (("注文番号", order.order_id), ("取引", order.side), ("市場", "東証"),
                            ("未約定株数", f"{order.open_quantity}株")):
        found = [value for name, value in rows if name == label]
        if len(found) != 1 or found[0].replace(",", "") != expected:
            raise OrderFormError(f"The modification screen shows another value for {label}")


def _to_confirmation(form, password):
    form.to_confirmation(password, lambda heading: heading == _CONFIRMATION, lambda heading: "受付" in heading or "完了" in heading)


def _verify_order(rows, order):
    """Check the table of the order on the confirmation screen against the listed order."""
    _verify_order_type(rows, order.order_type)
    for label, expected in (("取引", order.side), ("注文番号", order.order_id), ("銘柄コード", order.code), ("市場", "東証")):
        if _row(rows, label) != expected:
            raise OrderFormError(f"The confirmation shows another value for {label}")
    for label, shares in (("注文株数", order.quantity), ("未約定株数", order.open_quantity)):
        if _numbers(_row(rows, label)) != [Decimal(shares)]:
            raise OrderFormError(f"The confirmation shows another value for {label}")


def _verify_items(changes, labels):
    # An additional row would be a change which was not requested.
    if set(changes) != set(labels):
        raise OrderFormError("The confirmation does not list exactly the expected changes")


def _verify_stop_changes(changes, trigger, limit):
    _verify_items(changes, ("訂正執行条件", "訂正価格"))
    if changes["訂正執行条件"] != "--":
        raise OrderFormError("The confirmation shows another execution condition")
    _verify_stop(changes["訂正価格"], trigger, limit)


def _verify_oco_changes(changes, rows, profit, trigger, limit):
    method, price, condition = "OCO1(指値)/訂正執行条件", "OCO1(指値)/訂正価格", "OCO2(逆指値)/訂正条件"
    _verify_items(changes, (method, price, condition, "期間"))
    if changes[method] != "指値":
        raise OrderFormError("The confirmation shows another execution condition for the take profit order")
    if _numbers(changes[price]) != [profit]:
        raise OrderFormError("The confirmation shows another take profit price")
    _verify_stop(changes[condition], trigger, limit)
    # The period is not changed here.
    period = _date(changes["期間"])
    if period is None or period != _date(_row(rows, "注文期間")):
        raise OrderFormError("The confirmation shows another period")


def _check_order_id(order_id):
    if not isinstance(order_id, str) or not re.fullmatch(r"[0-9]+", order_id):
        raise OrderFormError("order_id must be the order number as text, as list_orders returns it")


def prepare_stop_modification(driver, password, order_id, trigger_price, limit_price=None, timeout=20):
    """From the order inquiry, change a stop sell: at or below trigger_price, sell at the market or at limit_price."""
    # The whole stop condition is replaced: limit_price=None changes a limit order to a market order.
    # Raises UnverifiedConfirmation if the confirmation screen is reached but does not match.
    _check_order_id(order_id)
    trigger = _price(trigger_price, "trigger_price")
    limit = None if limit_price is None else _price(limit_price, "limit_price")
    try:
        order = _target(driver, order_id, "逆指値注文", timeout)
        _open(driver, order, "normal", timeout)
        form = _Form(driver, "normal", timeout)
        method = _one(driver, "input#gsn_radio")
        if not method.is_selected():
            raise OrderFormError("The stop condition is not the selected method of the order")
        form.choices.append(method)
        form.text("input_trigger_price", _plain(trigger))
        form.choose("gsn_nariyuki" if limit is None else "gsn_sasine")
        if limit is not None:
            form.text("gsn_input_price", _plain(limit))
        _to_confirmation(form, password)
        with _on_confirmation():
            rows, changes = _confirmation_rows(driver), _confirmation_rows(driver, _CHANGES)
            _verify_order(rows, order)
            _verify_stop_changes(changes, trigger, limit)
    except exceptions.WebDriverException as error:
        raise OrderFormError(f"The modification could not be prepared: {type(error).__name__}") from None
    return PreparedModification(order_id, order.code, order.order_type, order.open_quantity, rows, changes)


def prepare_oco_modification(driver, password, order_id, take_profit, stop_trigger, stop_limit=None, timeout=20):
    """From the order inquiry, change an OCO sell: the take profit limit and the whole stop condition."""
    # All prices are replaced: stop_limit=None sells at the market after the trigger.
    # Raises UnverifiedConfirmation if the confirmation screen is reached but does not match.
    _check_order_id(order_id)
    profit, trigger = _price(take_profit, "take_profit"), _price(stop_trigger, "stop_trigger")
    limit = None if stop_limit is None else _price(stop_limit, "stop_limit")
    if profit <= trigger:
        raise OrderFormError("take_profit must be above stop_trigger")
    try:
        order = _target(driver, order_id, "OCO注文", timeout)
        _open(driver, order, "oco", timeout)
        form = _Form(driver, "oco", timeout)
        form.text("oco1_input_price", _plain(profit))
        form.text("oco2_input_trigger_price", _plain(trigger))
        form.choose("oco2_nariyuki" if limit is None else "oco2_sasine")
        if limit is not None:
            form.text("oco2_gsn_input_price", _plain(limit))
        _to_confirmation(form, password)
        with _on_confirmation():
            rows, changes = _confirmation_rows(driver), _confirmation_rows(driver, _CHANGES)
            _verify_order(rows, order)
            _verify_oco_changes(changes, rows, profit, trigger, limit)
    except exceptions.WebDriverException as error:
        raise OrderFormError(f"The modification could not be prepared: {type(error).__name__}") from None
    return PreparedModification(order_id, order.code, order.order_type, order.open_quantity, rows, changes)
