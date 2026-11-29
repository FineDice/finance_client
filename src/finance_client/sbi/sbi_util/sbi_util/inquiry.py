"""Read holdings and orders from the SBI inquiry screens. Nothing is clicked or typed here."""

# A screen which doesn't match the surveyed structure stops the read with InquiryError. A partial
# or guessed result could make a caller believe that a holding has no protective order.

from dataclasses import dataclass, replace
import re
from typing import Optional
import unicodedata

from selenium.common import exceptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from .read_recovery import EMPTY, normalize

_CODE = re.compile(r"[0-9][0-9A-Z]{3}")
# A number is accepted only with its whole text: an optional bracket and unit, nothing else.
_NUMBER = r"((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?)"
_NUMBER_TEXT = re.compile(rf"\(?\s*{_NUMBER}\s*(?:株|円)?\s*\)?")
_QUANTITIES = re.compile(rf"{_NUMBER}\s*株?\s*\(\s*{_NUMBER}\s*(?:株\s*)?\)?")  # shares (open shares)
_MARKET_PRICE = re.compile(r"(?:--|成行)\s*円?")
_DATE = re.compile(r"(?:\d{2}|\d{4})/\d{1,2}/\d{1,2}")
_SPOT_SIDES = ("現物買", "現物売")
# Surveyed order types, with the number of condition rows below the order's two rows.
_CONDITION_ROWS = {"通常注文": 0, "逆指値注文": 1, "OCO注文": 1}
# The condition row of an OCO order, without spaces: "現在値がN円以下になった時点で成行に訂正" (or "…でM円に訂正").
_OCO_TRIGGER = re.compile(rf"(?:OCO:?)?現在値が{_NUMBER}円(以上|以下)になった時点で((?:(?!になった時点で).)+)に訂正")
# The condition row of a stop order: "逆指値:現在値がN円以上になった時点で成行で執行". Only a market order has been seen.
_STOP_TRIGGER = re.compile(rf"(?:逆指値:?)?現在値が{_NUMBER}円(以上|以下)になった時点で((?:(?!になった時点で).)+)で執行")
_TRIGGERS = {"逆指値注文": _STOP_TRIGGER, "OCO注文": _OCO_TRIGGER}


class InquiryError(RuntimeError):
    """The displayed data could not be read completely; do not treat this as an empty account."""


@dataclass(frozen=True)
class Holding:
    code: str
    name: str
    quantity: int  # shares held, including those in open sell orders
    ordered_quantity: int  # shares in open sell orders
    average_price: float
    current_price: float
    account: str

    @property
    def sellable_quantity(self) -> int:
        return self.quantity - self.ordered_quantity


@dataclass(frozen=True)
class Order:
    order_id: str
    status: str  # as displayed, e.g. "注文中"
    order_type: str  # "通常注文", "逆指値注文" or "OCO注文"
    code: str
    name: str
    side: str  # "現物買" or "現物売"
    account: str
    ordered_on: str
    expires_on: str
    quantity: int  # shares
    open_quantity: int  # shares not yet executed
    condition: str  # as displayed, e.g. "指値"
    price: Optional[float]  # None for a market order, and for a stop order whose prices are in condition_detail
    condition_detail: Optional[str] = None  # text of the condition row of a stop or OCO order, as displayed
    # Read from the condition row of a stop or OCO order; all None if its text is not the known one.
    trigger_price: Optional[float] = None
    trigger_direction: Optional[str] = None  # "以上" or "以下": which side of the price triggers
    triggered_order: Optional[str] = None  # what is executed or changed to after the trigger, as displayed, e.g. "成行" or "800円"
    triggered_price: Optional[float] = None  # the limit price after the trigger; None unless shown as "N円"


def _number(text, whole=False):
    match = _NUMBER_TEXT.fullmatch(unicodedata.normalize("NFKC", str(text)).strip())
    if match is None or (whole and "." in match[1]):
        raise InquiryError("A number on the screen could not be read")
    number = match[1].replace(",", "")
    return int(number) if whole else float(number)


def _lines(element):
    return [line.strip() for line in element.text.split("\n") if line.strip()]


def _one(element, selector):
    found = element.find_elements(By.CSS_SELECTOR, selector)
    if len(found) != 1:
        raise InquiryError("The screen layout is not the surveyed one")
    return found[0]


def _says_empty(driver, task):
    body = normalize(driver.find_element(By.TAG_NAME, "body").text)
    return any(normalize(message) in body for message in EMPTY[task])


def _wait_for_list(driver, task, selector, timeout):
    """Return the list elements, or an empty list only if the screen says that there is nothing."""

    def shown(browser):
        elements = browser.find_elements(By.CSS_SELECTOR, selector)
        if elements:
            return ("list", elements)
        if _says_empty(browser, task):
            return ("empty", [])
        return False

    try:
        return WebDriverWait(driver, timeout, ignored_exceptions=(exceptions.StaleElementReferenceException,)).until(shown)[1]
    except exceptions.TimeoutException:
        raise InquiryError("Neither the list nor an explicit empty message is shown") from None


def _reject_paging(driver):
    for link in driver.find_elements(By.PARTIAL_LINK_TEXT, "次へ"):
        if link.is_displayed():
            raise InquiryError("The list continues on another page; a partial list is not returned")


def read_holdings(driver, timeout=20):
    """Return the holdings shown on the holding list, for every account section."""
    try:
        tables = _wait_for_list(driver, "positions", "ul.seeds-table", timeout)
        if not tables:
            return []
        _reject_paging(driver)
        holdings = []
        for table in tables:
            header = normalize(_one(table, "li.seeds-table-header").text)
            if "保有株数(売却注文中)" not in header or "取得単価現在値" not in header:
                raise InquiryError("The holding columns are not the surveyed ones")
            account = table.find_element(By.XPATH, "preceding::h4[contains(@class,'seeds-headline-sm')][1]").text.strip()
            rows = table.find_elements(By.CSS_SELECTOR, "li.seeds-table-row")
            if not rows:
                raise InquiryError("A holding table has no rows")
            for row in rows:
                name = _one(row, ".col-brand a").text.strip()
                codes = [line for line in _lines(_one(row, ".col-brand")) if _CODE.fullmatch(line)]
                quantities = row.find_elements(By.CSS_SELECTOR, ".col-hold .seeds-wd-fit > .seeds-inline:first-child")
                prices = row.find_elements(By.CSS_SELECTOR, ".col-unit .seeds-wd-fit > .seeds-inline:first-child")
                if not name or len(codes) != 1 or len(quantities) != 2 or len(prices) != 2 or not account:
                    raise InquiryError("A holding row could not be read")
                quantity, ordered = (_number(element.text, whole=True) for element in quantities)
                if ordered > quantity:
                    raise InquiryError("More shares are on order than held")
                average, current = (_number(element.text) for element in prices)
                holdings.append(Holding(codes[0], name, quantity, ordered, average, current, account))
        return holdings
    except exceptions.WebDriverException as error:
        raise InquiryError(f"The holding list could not be read: {type(error).__name__}") from None


def _read_order(first, second):
    upper = first.find_elements(By.XPATH, "./td")
    lower = second.find_elements(By.XPATH, "./td")
    if len(upper) != 6 or len(lower) != 5:
        raise InquiryError("An order row has not been surveyed (for example a condition or execution row)")
    order_id = _one(upper[0], "a p").text.strip()
    link = _one(upper[3], "a")
    name = link.text.strip()
    # The cell shows the name link, the code and the market; their order in the page is not fixed here.
    rest = upper[3].text.replace(name, " ", 1)
    codes = re.findall(rf"(?<![0-9A-Za-z])({_CODE.pattern})(?![0-9A-Za-z])", rest)
    side = _one(lower[0], "p.seeds-sticker").text.strip()
    account = " ".join(lower[0].text.replace(side, "", 1).split())
    dates = _lines(lower[1])
    shares = _QUANTITIES.fullmatch(unicodedata.normalize("NFKC", lower[2].text).strip())
    if shares is None:
        raise InquiryError("The shares of an order could not be read")
    quantities = [_number(group, whole=True) for group in shares.groups()]
    condition = " ".join(lower[3].text.split())
    prices = _lines(lower[4])
    order_type = normalize(upper[2].text)
    if (not re.fullmatch(r"\d+", order_id) or not name or len(codes) != 1 or "/" not in rest or side not in _SPOT_SIDES
            or len(dates) != 2 or not all(_DATE.fullmatch(date) for date in dates)
            or quantities[1] > quantities[0] or not condition or not prices):
        raise InquiryError("An order could not be read")
    first_price = unicodedata.normalize("NFKC", prices[0])
    unpriced_stop = order_type == "逆指値注文" and condition == "-" and first_price == "-"
    price = None if unpriced_stop or _MARKET_PRICE.fullmatch(first_price) else _number(first_price)
    return Order(order_id, normalize(upper[1].text), order_type, codes[0], name, side, account,
                 dates[0], dates[1], quantities[0], quantities[1], condition, price)


def _read_order_rows(rows):
    orders, index = [], 0
    while index < len(rows):
        if index + 1 >= len(rows):
            raise InquiryError("An order row has no second row")
        order = _read_order(rows[index], rows[index + 1])
        index += 2
        details = []
        while index < len(rows) and len(rows[index].find_elements(By.XPATH, "./td")) == 1:
            details.append(" ".join(rows[index].text.split()))
            index += 1
        expected = _CONDITION_ROWS.get(order.order_type)
        if expected is None or len(details) != expected or not all(details):
            raise InquiryError("The order type or its condition rows are not the surveyed ones")
        if details:
            order = replace(order, condition_detail=details[0])
            trigger = _TRIGGERS[order.order_type].fullmatch(normalize(details[0]))
            if trigger:
                limit = _number(trigger[3]) if re.fullmatch(rf"{_NUMBER}円", trigger[3]) else None
                order = replace(order, trigger_price=_number(trigger[1]), trigger_direction=trigger[2],
                                triggered_order=trigger[3], triggered_price=limit)
        orders.append(order)
    return orders


def read_orders(driver, timeout=20):
    """Return the orders listed on the order inquiry, in the view the screen shows (normal, stop and OCO orders)."""
    # IFD and IFDOCO orders and execution rows have not been surveyed, so such a list raises InquiryError.
    try:
        tables = _wait_for_list(driver, "orders", "table.seeds-complex-table", timeout)
        if not tables:
            return []
        if len(tables) != 1:
            raise InquiryError("More than one order table is shown")
        _reject_paging(driver)
        counts = re.findall(r"注文件数[:：]\s*([0-9,]+)\s*件", driver.find_element(By.TAG_NAME, "body").text)
        if len(counts) != 1:
            raise InquiryError("The number of orders is not shown")
        rows = tables[0].find_elements(By.XPATH, "./tbody/tr")
        count = int(counts[0].replace(",", ""))
        if count == 0 and not rows and not _says_empty(driver, "orders"):
            raise InquiryError("The order table is empty without the message that there are no orders")
        orders = _read_order_rows(rows)
        if len(orders) != count:
            raise InquiryError("The listed orders don't match the number of orders (unsurveyed rows or paging)")
        return orders
    except exceptions.WebDriverException as error:
        raise InquiryError(f"The order list could not be read: {type(error).__name__}") from None
