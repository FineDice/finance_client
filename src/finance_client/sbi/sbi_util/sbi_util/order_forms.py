"""Fill the SBI stop, OCO and IFDOCO order forms up to the confirmation screen. No order is ever placed here."""

# The only button pressed on an order form is the link to the confirmation screen, after "skip
# confirmation" has been unticked. Nothing is pressed on the confirmation screen. Any difference
# from the surveyed screens raises OrderFormError instead of guessing.

from contextlib import contextmanager
from dataclasses import dataclass
import datetime
from decimal import Decimal
import re
import unicodedata

from selenium.common import exceptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from .inquiry import InquiryError, read_holdings
from .read_recovery import normalize
from .selenium_recovery import ActionOutcomeUnknown, OperationRecoveryError

_ACCOUNT = "特定預り"
_PERIOD_FIELDS = {"normal": [("selected_limit_in", "limit_in")], "oco": [("oco_selected_limit_in", "oco_limit_in")],
                  "ifdoco": [("ifoco_selected_limit_in", "ifoco_limit_in"), ("doneoco_selected_limit_in", "doneoco_limit_in")]}
_NUMBER = re.compile(r"(?<![0-9.,])(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?(?![0-9]|[.,][0-9])")
_DATE = re.compile(r"(\d{4}|\d{2})/(\d{1,2})/(\d{1,2})")


class OrderFormError(OperationRecoveryError):
    """Preparation stopped; no order was placed."""

    order_not_submitted = True


class UnverifiedConfirmation(OrderFormError):
    """The confirmation screen is shown, but it could not be verified against the request."""


@dataclass(frozen=True)
class PreparedOrder:
    """A form which reached the confirmation screen. The browser stays there; no order has been placed."""

    code: str
    side: str
    order_type: str  # "逆指値", "OCO" or "IFDOCO"
    quantity: int  # shares
    rows: dict  # the confirmation table, label -> text, without spaces; IFDOCO labels start with "IFD1/" or "IFD2/"


def _price(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise OrderFormError(f"{name} must be a number")
    price = Decimal(str(value))
    if not price.is_finite() or price <= 0 or price != price.quantize(Decimal("0.1")):
        raise OrderFormError(f"{name} must be a positive price with at most one decimal")
    return price


def _plain(price):
    text = format(price, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _check_request(code, quantity, expires_on):
    if not isinstance(code, str) or not re.fullmatch(r"[0-9][0-9A-Z]{3}", code):
        raise OrderFormError("code must be a four character security code")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise OrderFormError("quantity must be a positive number of shares")
    # A datetime is also a date, but its time would be silently ignored.
    if expires_on is not None and (isinstance(expires_on, datetime.datetime) or not isinstance(expires_on, datetime.date)):
        raise OrderFormError("expires_on must be a date, or None for today only")


def _one(driver, selector, by=By.CSS_SELECTOR, visible=True):
    found = [element for element in driver.find_elements(by, selector) if not visible or element.is_displayed()]
    if len(found) != 1:
        raise OrderFormError(f"The form is not the surveyed one: {selector}")
    return found[0]


def _headings(driver):
    return [normalize(element.text) for element in driver.find_elements(By.TAG_NAME, "h2") if element.is_displayed()]


def _wait(driver, condition, timeout, message):
    try:
        return WebDriverWait(driver, timeout, ignored_exceptions=(exceptions.StaleElementReferenceException,)).until(condition)
    except exceptions.TimeoutException:
        raise OrderFormError(message) from None


def _check(driver, element, name):
    """Select a radio button and verify it."""
    if not element.is_selected():
        element.click()
    if not element.is_selected():
        raise OrderFormError(f"{name} could not be selected")


class _Form:
    """The input page of one order type; remembers what was entered so that it can be verified before continuing."""

    def __init__(self, driver, tab, timeout):
        self.driver, self.tab, self.timeout = driver, tab, timeout  # tab is also the id of the input table
        self.texts, self.choices = {}, []

    def shares(self, identifier, quantity):
        table = _one(self.driver, f"#{self.tab}")
        units = set(re.findall(r"売買単位:([0-9,]+)", normalize(table.text)))
        if len(units) != 1:
            raise OrderFormError("The trading unit could not be read")
        if quantity % int(units.pop().replace(",", "")):
            raise OrderFormError("quantity must be a multiple of the trading unit")
        self.text(identifier, str(quantity))

    def text(self, identifier, value):
        element = _one(self.driver, f"input#{identifier}")
        element.clear()
        element.send_keys(value)
        self.texts[identifier] = value

    def choose(self, identifier):
        element = _one(self.driver, f"input#{identifier}")
        _check(self.driver, element, identifier)
        self.choices.append(element)

    def period(self, expires_on):
        label = "当日中" if expires_on is None else "期間指定"
        for radio_name, select_name in _PERIOD_FIELDS[self.tab]:
            radios = [radio for radio in self.driver.find_elements(By.NAME, radio_name)
                      if radio.is_displayed() and normalize(radio.find_element(By.XPATH, "..").text) == label]
            if len(radios) != 1:
                raise OrderFormError("The order period choices are not the surveyed ones")
            _check(self.driver, radios[0], label)
            self.choices.append(radios[0])
            if expires_on is None:
                continue
            select = _one(self.driver, f"select[name='{select_name}']")
            options = [option for option in select.find_elements(By.TAG_NAME, "option") if _date(option.text) == expires_on]
            if len(options) != 1:
                raise OrderFormError("expires_on is not one of the dates the form offers")
            options[0].click()
            if not options[0].is_selected():
                raise OrderFormError("The expiry date could not be selected")
            self.choices.append(options[0])

    def to_confirmation(self, password, is_confirmation, is_receipt):
        """Press the link to the confirmation screen. The two predicates classify a shown heading."""
        if not password:
            raise OrderFormError("The trading password is required to reach the confirmation screen")
        password_field = _one(self.driver, "input#pwd3")
        password_field.clear()
        password_field.send_keys(password)
        skip = _one(self.driver, "input#shouryaku")
        if skip.is_selected():
            skip.click()
        for identifier, value in self.texts.items():
            if _one(self.driver, f"input#{identifier}").get_property("value") != value:
                raise OrderFormError("An entered value was not retained")
        if password_field.get_property("value") != password or not all(choice.is_selected() for choice in self.choices):
            raise OrderFormError("An entered value or choice was not retained")
        # Checked last: with the box ticked, the form offers a button which places the order at once.
        if skip.is_selected() or any(button.is_displayed() for button in self.driver.find_elements(By.ID, "botton2")):
            raise OrderFormError("Confirmation could not be required; nothing was pressed")
        button = _one(self.driver, "a#botton1")
        if len(button.find_elements(By.CSS_SELECTOR, "img[alt='注文確認画面へ']")) != 1:
            raise OrderFormError("The link to the confirmation screen is not the surveyed one")
        button.click()

        def arrived(_):
            headings = _headings(self.driver)
            if any(is_receipt(heading) for heading in headings):
                raise ActionOutcomeUnknown("A receipt is shown instead of a confirmation: check the order inquiry before anything else")
            return any(is_confirmation(heading) for heading in headings)

        _wait(self.driver, arrived, self.timeout, "The confirmation screen was not shown; check the form for an error message")


def _order_input(driver, side, tab, timeout):
    """Show the input of one order type on the order input page of side."""
    _wait(driver, lambda _: normalize(f"注文入力({side})") in _headings(driver), timeout, f"The {side} order input is not shown")
    link = _one(driver, f"a#stocktype_{tab}")
    if "md-l-current" not in (link.get_attribute("class") or "").split():
        link.click()
    _wait(driver, lambda _: "md-l-current" in (_one(driver, f"a#stocktype_{tab}").get_attribute("class") or "").split()
          and driver.find_element(By.ID, tab).is_displayed(), timeout, "The order type could not be selected")
    return _Form(driver, tab, timeout)


def _to_order_confirmation(form, password, side):
    form.to_confirmation(password, lambda heading: heading == normalize(f"注文確認({side})"),
                         lambda heading: heading.startswith("注文受付"))


@contextmanager
def _on_confirmation():
    """Report every failure from here on as one which leaves the confirmation screen open."""
    try:
        yield
    except OrderFormError as error:
        raise UnverifiedConfirmation(str(error)) from None
    except exceptions.WebDriverException as error:
        raise UnverifiedConfirmation(f"The confirmation screen could not be read: {type(error).__name__}") from None


def _date(text):
    match = _DATE.search(unicodedata.normalize("NFKC", text))
    if not match:
        return None
    year = int(match[1])
    try:
        return datetime.date(year + 2000 if year < 100 else year, int(match[2]), int(match[3]))
    except ValueError:
        return None


def _confirmation_rows(driver, title="ご注文内容"):
    """Read a confirmation table. A row with a label only ("IFD1", "IFD2") starts a section."""
    # The innermost table with this heading; the page nests it in layout tables.
    tables = driver.find_elements(By.XPATH, f"//b[normalize-space()='{title}']/ancestor::table[1]")
    tables = [table for table in tables if table.is_displayed()]
    if len(tables) != 1:
        raise OrderFormError("The confirmation table is not the surveyed one")
    rows, sections = {}, []
    for row in tables[0].find_elements(By.XPATH, "./tbody/tr[th]"):
        label = normalize(row.find_element(By.XPATH, "./th").text)
        values = row.find_elements(By.XPATH, "./td")
        if not values:
            if label != f"IFD{len(sections) + 1}" or len(sections) >= 2:
                raise OrderFormError("The sections of the confirmation table are not the surveyed ones")
            sections.append(label)
            continue
        key = f"{sections[-1]}/{label}" if sections else label
        if len(values) != 1 or key in rows:
            raise OrderFormError("A confirmation row is not the surveyed one or appears twice")
        rows[key] = normalize(values[0].text)
    return rows


def read_confirmation(driver, title="ご注文内容"):
    """Return the rows of a table of the shown confirmation screen, label -> text. Used to examine an unverified one."""
    return _confirmation_rows(driver, title)


def _row(rows, label):
    if label not in rows:
        raise OrderFormError(f"The confirmation screen has no row {label}; the order was not verified")
    return rows[label]


def _numbers(text):
    return [Decimal(number.replace(",", "")) for number in _NUMBER.findall(text)]


def _verify_common(rows, code, side, quantity):
    if _row(rows, "取引") != side or _row(rows, "銘柄コード") != code:
        raise OrderFormError("The confirmation shows another security or side")
    if _row(rows, "市場") != "東証":
        raise OrderFormError("The confirmation shows another market")
    if _numbers(_row(rows, "株数")) != [Decimal(quantity)]:
        raise OrderFormError("The confirmation shows another number of shares")
    if _row(rows, "預り区分") != _ACCOUNT:
        raise OrderFormError("The confirmation shows another account")


def _verify_period(text, expires_on):
    if (text != "当日注文") if expires_on is None else (_date(text) != expires_on):
        raise OrderFormError("The confirmation shows another period")


def _verify_stop(text, trigger, limit):
    """Check a stop condition such as "現在値がN円以下になった時点で成行に訂正"."""
    match = re.search(r"現在値が([0-9,.]+)円以下(.*)", text)
    if not match or _numbers(match[1]) != [trigger]:
        raise OrderFormError("The confirmation shows another stop condition")
    after = match[2]
    # No execution condition was requested (不成, 引指, 寄指, 引成, 寄成).
    wrong = any(condition in after for condition in ("不成", "引", "寄"))
    if wrong or (limit is None and "成行" not in after) or (limit is not None and (_numbers(after) != [limit] or "成行" in after)):
        raise OrderFormError("The confirmation shows another order after the stop")


def _verify_order_type(rows, order_type):
    # The order type is the first row of the table (labelled "注文種別" on the IFDOCO confirmation).
    if next(iter(rows.values()), None) != order_type:
        raise OrderFormError(f"The order type row of the confirmation does not show {order_type}")


def _verify_oco(rows, section, profit, trigger, limit):
    if _row(rows, f"{section}OCO1(指値)/執行条件") != "指値":
        raise OrderFormError("The confirmation shows another execution condition for the take profit order")
    if _numbers(_row(rows, f"{section}OCO1(指値)/価格")) != [profit]:
        raise OrderFormError("The confirmation shows another take profit price")
    _verify_stop(_row(rows, f"{section}OCO2(逆指値)/条件"), trigger, limit)


def _verify_ifdoco(rows, code, quantity, buy, profit, trigger, limit, expires_on):
    _verify_order_type(rows, "IFDOCO注文")
    first = {label[len("IFD1/"):]: value for label, value in rows.items() if label.startswith("IFD1/")}
    _verify_common(first, code, "現物買", quantity)
    if _row(rows, "IFD2/取引") != "現物売":
        raise OrderFormError("The confirmation shows another sell side")
    if _row(first, "執行条件") != ("成行" if buy is None else "指値"):
        raise OrderFormError("The confirmation shows another method for the buy order")
    # A market order must show no price at all; a limit order exactly the requested one.
    if _numbers(_row(first, "価格")) != ([] if buy is None else [buy]):
        raise OrderFormError("The confirmation shows another buy price")
    for section in ("IFD1/", "IFD2/"):
        _verify_period(_row(rows, f"{section}期間"), expires_on)
    _verify_oco(rows, "IFD2/", profit, trigger, limit)


def open_sell_page(driver, code, quantity, timeout=20):
    """From the holding list, open the sell page of one specific-account holding which can be sold."""
    _check_request(code, quantity, None)
    try:
        holdings = read_holdings(driver, timeout)
    except InquiryError as error:
        raise OrderFormError(f"The holding list could not be read: {error}") from None
    matching = [holding for holding in holdings if holding.code == code and holding.account == _ACCOUNT]
    if len(matching) != 1:
        raise OrderFormError("Exactly one holding of the security in the specific account is required")
    if matching[0].sellable_quantity < quantity:
        raise OrderFormError("Fewer shares are free to sell than requested; check the open sell orders")
    links = []
    for table in driver.find_elements(By.CSS_SELECTOR, "ul.seeds-table"):
        account = table.find_element(By.XPATH, "preceding::h4[contains(@class,'seeds-headline-sm')][1]").text.strip()
        for row in table.find_elements(By.CSS_SELECTOR, "li.seeds-table-row"):
            lines = [line.strip() for line in row.find_element(By.CSS_SELECTOR, ".col-brand").text.split("\n")]
            if account == _ACCOUNT and code in lines:
                links += [link for link in row.find_elements(By.CSS_SELECTOR, ".col-operation a") if link.text.strip() == "売却"]
    if len(links) != 1:
        raise OrderFormError("The sell link of the holding is not unique")
    links[0].click()


def prepare_stop_sell(driver, password, code, quantity, trigger_price, limit_price=None, expires_on=None, timeout=20):
    """On the sell page, prepare a stop sell: at or below trigger_price, sell at the market or at limit_price."""
    _check_request(code, quantity, expires_on)
    trigger = _price(trigger_price, "trigger_price")
    limit = None if limit_price is None else _price(limit_price, "limit_price")
    try:
        form = _order_input(driver, "現物売", "normal", timeout)
        market = _one(driver, "select#input_market_normal")
        if [normalize(o.text) for o in market.find_elements(By.TAG_NAME, "option") if o.is_selected()] != ["東証"]:
            raise OrderFormError("Stop orders require the Tokyo market")
        if normalize(_one(driver, "#normal #sell_hitokutei_trade_kbn").text) != _ACCOUNT:
            raise OrderFormError("The holding is not in the specific account")
        form.shares("input_quantity", quantity)
        form.choose("gyakusashine_gsn2")
        form.text("input_trigger_price", _plain(trigger))
        form.choose("gyakusashine_nariyuki" if limit is None else "gyakusashine_sashine")
        if limit is not None:
            form.text("gsn_input_price", _plain(limit))
        form.period(expires_on)
        _to_order_confirmation(form, password, "現物売")
        with _on_confirmation():
            rows = _confirmation_rows(driver)
            _verify_order_type(rows, "逆指値注文")
            _verify_common(rows, code, "現物売", quantity)
            _verify_period(_row(rows, "期間"), expires_on)
            # The label of the row with the condition is not relied on: exactly one row must hold it.
            conditions = [text for text in rows.values() if "現在値が" in text]
            if len(conditions) != 1:
                raise OrderFormError("The confirmation does not show one stop condition")
            _verify_stop(conditions[0], trigger, limit)
    except exceptions.WebDriverException as error:
        raise OrderFormError(f"The form could not be prepared: {type(error).__name__}") from None
    return PreparedOrder(code, "現物売", "逆指値", quantity, rows)


def prepare_oco_sell(driver, password, code, quantity, take_profit, stop_trigger, stop_limit=None, expires_on=None, timeout=20):
    """On the sell page, prepare an OCO sell: a limit at take_profit, replaced by a stop at or below stop_trigger."""
    _check_request(code, quantity, expires_on)
    profit, trigger = _price(take_profit, "take_profit"), _price(stop_trigger, "stop_trigger")
    limit = None if stop_limit is None else _price(stop_limit, "stop_limit")
    if profit <= trigger:
        raise OrderFormError("take_profit must be above stop_trigger")
    try:
        form = _order_input(driver, "現物売", "oco", timeout)
        if normalize(_one(driver, "#oco #sell_hitokutei_trade_kbn").text) != _ACCOUNT:
            raise OrderFormError("The holding is not in the specific account")
        form.shares("oco_input_quantity", quantity)
        form.text("oco1_input_price", _plain(profit))
        form.text("oco2_input_trigger_price", _plain(trigger))
        form.choose("nariyuki_oco" if limit is None else "sashine_oco")
        if limit is not None:
            form.text("oco2_gsn_input_price", _plain(limit))
        form.period(expires_on)
        _to_order_confirmation(form, password, "現物売")
        with _on_confirmation():
            rows = _confirmation_rows(driver)
            _verify_order_type(rows, "OCO注文")
            _verify_common(rows, code, "現物売", quantity)
            _verify_period(_row(rows, "期間"), expires_on)
            _verify_oco(rows, "", profit, trigger, limit)
    except exceptions.WebDriverException as error:
        raise OrderFormError(f"The form could not be prepared: {type(error).__name__}") from None
    return PreparedOrder(code, "現物売", "OCO", quantity, rows)


def prepare_buy_ifdoco(driver, password, code, quantity, take_profit, stop_trigger, limit_price=None, stop_limit=None,
                       expires_on=None, timeout=20):
    """On the buy page, prepare a buy (market, or limit_price) which places a sell OCO when it is executed."""
    # If the period spans a rights date, the OCO may not be placed after the buy is executed: callers must
    # check for the stop order afterwards.
    _check_request(code, quantity, expires_on)
    profit, trigger = _price(take_profit, "take_profit"), _price(stop_trigger, "stop_trigger")
    buy = None if limit_price is None else _price(limit_price, "limit_price")
    limit = None if stop_limit is None else _price(stop_limit, "stop_limit")
    if profit <= trigger or (buy is not None and not trigger < buy < profit):
        raise OrderFormError("Prices must satisfy stop_trigger < limit_price < take_profit")
    try:
        form = _order_input(driver, "現物買", "ifdoco", timeout)
        form.shares("ifdoco_input_quantity", quantity)
        form.choose("nariyuki_ifdoco_u" if buy is None else "sashine_ifdoco_u")
        if buy is not None:
            form.text("ifoco_input_price", _plain(buy))
        accounts = _one(driver, "input[name='ifdoco_hitokutei_trade_kbn'][value='0']")
        _check(driver, accounts, _ACCOUNT)
        form.choices.append(accounts)
        form.text("doneoco1_input_price", _plain(profit))
        form.text("doneoco2_input_trigger_price", _plain(trigger))
        form.choose("nariyuki_ifdoco" if limit is None else "sashine_ifdoco")
        if limit is not None:
            form.text("doneoco2_gsn_input_price", _plain(limit))
        form.period(expires_on)
        _to_order_confirmation(form, password, "現物買")
        with _on_confirmation():
            rows = _confirmation_rows(driver)
            _verify_ifdoco(rows, code, quantity, buy, profit, trigger, limit, expires_on)
    except exceptions.WebDriverException as error:
        raise OrderFormError(f"The form could not be prepared: {type(error).__name__}") from None
    return PreparedOrder(code, "現物買", "IFDOCO", quantity, rows)
