"""Read executed trades of Japanese stocks from the SBI trade history and the list of today's executions."""

# Only the trade history form is filled and its "照会" button pressed: that button runs an inquiry and places
# nothing. A screen which does not match the surveyed structure raises InquiryError instead of a guess.

from dataclasses import dataclass
import datetime
import re
from typing import Optional
import unicodedata

from selenium.common import exceptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import Select, WebDriverWait

from .inquiry import InquiryError
from .read_recovery import normalize

_CODE = re.compile(r"(?<![0-9A-Za-z])([0-9][0-9A-Z]{3})(?![0-9A-Za-z])")
_NUMBER = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?")
_DATE = re.compile(r"(\d{4}|\d{2})/(\d{1,2})/(\d{1,2})")
_NONE = ("--", "-")
# The trade cell of the trade history: stock trades are read, mutual fund trades ("投信…") are skipped.
_STOCK_TRADES = {"株式現物買": "現物買", "株式現物売": "現物売"}
_SKIPPED_TRADE = re.compile(r"投信")
_SIDES = ("現物買", "現物売")
_HISTORY_TABLE = "//tr[td[1][normalize-space()='約定日']][td[4][contains(normalize-space(),'約定数量')]]/ancestor::table[1]"
_TODAY_TABLE = "//tr[td[1][normalize-space()='銘柄']][td[3][contains(normalize-space(),'約定日')]]/ancestor::table[1]"
_PERIOD_FIELDS = ("ref_from_yyyy", "ref_from_mm", "ref_from_dd", "ref_to_yyyy", "ref_to_mm", "ref_to_dd")


@dataclass(frozen=True)
class Execution:
    executed_on: datetime.date
    code: str
    name: str
    side: str  # "現物買" or "現物売"
    account: str  # as displayed, e.g. "特定/ --"
    quantity: int  # shares
    price: float  # the execution price per share
    settles_on: datetime.date
    amount: Optional[float]  # the settlement amount; None when shown as "--"
    market: Optional[str] = None  # as displayed in the trade history, e.g. "東証(外)"; None in today's list
    fee: Optional[float] = None  # None when shown as "--"
    tax: Optional[float] = None  # None when shown as "--"


def _text(element):
    return unicodedata.normalize("NFKC", element.text)


def _lines(element):
    return [" ".join(line.split()) for line in _text(element).split("\n") if line.strip()]


def _number(text, whole=False):
    """Read a number which is the whole text, apart from a unit and brackets."""
    match = re.fullmatch(rf"\(?\s*({_NUMBER.pattern})\s*(?:株|円)?\s*\)?", text.strip())
    if match is None or (whole and "." in match[1]):
        raise InquiryError("A number on the execution screen could not be read")
    value = match[1].replace(",", "")
    return int(value) if whole else float(value)


def _optional(text):
    return None if text.strip() in _NONE else _number(text)


def _date(text):
    match = _DATE.fullmatch(text.strip())
    if match is None:
        raise InquiryError("A date on the execution screen could not be read")
    year = int(match[1])
    try:
        return datetime.date(year + 2000 if year < 100 else year, int(match[2]), int(match[3]))
    except ValueError:
        raise InquiryError("A date on the execution screen is not a date") from None


def _one_table(driver, xpath):
    tables = [table for table in driver.find_elements(By.XPATH, xpath) if table.is_displayed()]
    if len(tables) != 1:
        raise InquiryError("The execution table is not the surveyed one")
    return tables[0]


def _reject_paging(driver):
    for link in driver.find_elements(By.TAG_NAME, "a"):
        if link.is_displayed() and re.search(r"次へ|次の\d*件", normalize(link.text)):
            raise InquiryError("The executions continue on another page; a partial list is not returned")


def _code_and_market(cell, name):
    rest = _text(cell).replace(name, " ", 1)
    codes = _CODE.findall(rest)
    if len(codes) != 1:
        raise InquiryError("The security code of an execution could not be read")
    market = " ".join(rest.replace(codes[0], " ", 1).split())
    return codes[0], market or None


def _history_row(row):
    """Return an Execution, or None for a mutual fund trade."""
    cells = row.find_elements(By.XPATH, "./td")
    if len(cells) != 7:
        raise InquiryError("A trade history row has not been surveyed")
    trades = [normalize(font.text) for font in cells[2].find_elements(By.TAG_NAME, "font")]
    if len(trades) != 1:
        raise InquiryError("The trade of a history row could not be read")
    if trades[0] not in _STOCK_TRADES:
        if _SKIPPED_TRADE.match(trades[0]):
            return None
        raise InquiryError("A trade history row is of a kind which has not been surveyed")
    # The cell holds the name, the code and the market as text separated by line breaks; the name comes first.
    name = " ".join(unicodedata.normalize("NFKC", row.parent.execute_script(
        "const node = arguments[0].firstChild; return node && node.nodeType === 3 ? node.textContent : '';", cells[1])).split())
    if not name:
        raise InquiryError("The name of a security in the trade history could not be read")
    code, market = _code_and_market(cells[1], name)
    account = " ".join(_text(cells[2]).replace(cells[2].find_element(By.TAG_NAME, "font").text, " ", 1).split())
    amounts, costs = _lines(cells[3]), _lines(cells[4])
    settlement = cells[5].find_elements(By.XPATH, "./div")
    totals = cells[5].find_elements(By.XPATH, "./b")
    if len(amounts) != 2 or len(costs) != 2 or len(settlement) != 1 or len(totals) != 1 or not account:
        raise InquiryError("A trade history row could not be read")
    return Execution(_date(cells[0].text), code, name, _STOCK_TRADES[trades[0]], account, _number(amounts[0], whole=True),
                     _number(amounts[1]), _date(settlement[0].text), _optional(_text(totals[0])), market,
                     _optional(costs[0]), _optional(costs[1]))


def _shown_range(driver):
    """Return the (first, last) row numbers the page says it shows, e.g. "1~5件"."""
    found = re.findall(r"([0-9,]+)\s*[~～〜]\s*([0-9,]+)\s*件", _text(driver.find_element(By.TAG_NAME, "body")))
    if len(found) != 1:
        raise InquiryError("The number of shown executions is not shown once")
    return tuple(int(number.replace(",", "")) for number in found[0])


def read_trade_history(driver):
    """Return the stock executions shown on the trade history after an inquiry; mutual fund rows are skipped."""
    try:
        table = _one_table(driver, _HISTORY_TABLE)
        _reject_paging(driver)
        rows = table.find_elements(By.XPATH, "./tbody/tr")[1:]
        first, last = _shown_range(driver)
        if (first, last) != (1, len(rows)):
            raise InquiryError("The shown executions are not all of the inquiry (paging or unsurveyed rows)")
        return [execution for execution in (_history_row(row) for row in rows) if execution is not None]
    except exceptions.WebDriverException as error:
        raise InquiryError(f"The trade history could not be read: {type(error).__name__}") from None


def _today_row(row):
    cells = row.find_elements(By.XPATH, "./td")
    if len(cells) != 9:
        raise InquiryError("A row of today's executions has not been surveyed")
    names = [link.text.strip() for link in cells[0].find_elements(By.TAG_NAME, "a")]
    sides = [normalize(font.text) for font in cells[1].find_elements(By.TAG_NAME, "font")]
    dates = _DATE.findall(_text(cells[2]))
    if len(names) != 1 or not names[0] or len(sides) != 1 or sides[0] not in _SIDES or len(dates) != 2:
        raise InquiryError("A row of today's executions could not be read")
    code, _ = _code_and_market(cells[0], names[0])
    account = " ".join(_text(cells[1]).replace(cells[1].find_element(By.TAG_NAME, "font").text, " ", 1).split())
    # The settlement amount is shown with a second value in brackets, e.g. "123,400 (--)".
    amount = re.fullmatch(r"(\S+)\s*\(.*\)", _text(cells[7]).strip())
    if amount is None:
        raise InquiryError("The settlement amount of an execution could not be read")
    executed, settles = (_date("/".join(parts)) for parts in dates)
    return Execution(executed, code, names[0], sides[0], account, _number(_text(cells[3]), whole=True), _number(_text(cells[4])),
                     settles, _optional(amount[1]), None, _optional(_text(cells[5])), _optional(_text(cells[6])))


def read_today_executions(driver):
    """Return the executions on the list of today's executions (国内株式(現物))."""
    # The screen without executions has not been surveyed, so an empty list raises InquiryError.
    try:
        table = _one_table(driver, _TODAY_TABLE)
        _reject_paging(driver)
        rows = table.find_elements(By.XPATH, "./tbody/tr")[1:]
        if not rows:
            raise InquiryError("The list of today's executions has no rows")
        return [_today_row(row) for row in rows]
    except exceptions.WebDriverException as error:
        raise InquiryError(f"Today's executions could not be read: {type(error).__name__}") from None


def follow_link(driver, text, timeout=20):
    """Press the only shown link with this text and wait for the screen it opens."""
    # Returns the handle of a window it opened, which the caller closes after reading, or None.
    try:
        links = [link for link in driver.find_elements(By.TAG_NAME, "a") if link.is_displayed() and normalize(link.text) == text]
        if len(links) != 1:
            raise InquiryError(f"The page does not have exactly one shown link: {text}")
        windows, url = driver.window_handles, driver.current_url
        links[0].click()

        def moved(browser):
            if len(browser.window_handles) > len(windows) or browser.current_url != url:
                return True
            try:
                links[0].is_enabled()
                return False
            except exceptions.StaleElementReferenceException:
                return True

        WebDriverWait(driver, timeout).until(moved)
        opened = [window for window in driver.window_handles if window not in windows]
        if opened:
            driver.switch_to.window(opened[0])
        return opened[0] if opened else None
    except exceptions.TimeoutException:
        raise InquiryError(f"The link did not open a screen: {text}") from None
    except exceptions.WebDriverException as error:
        raise InquiryError(f"The link could not be followed: {type(error).__name__}") from None


def _choose(select, value, name):
    options = [option for option in select.options if re.sub(r"\D", "", option.text) != ""
               and int(re.sub(r"\D", "", option.text)) == value]
    if len(options) != 1:
        raise InquiryError(f"The trade history does not offer {name} {value}")
    options[0].click()
    if not options[0].is_selected():
        raise InquiryError(f"The {name} of the period could not be selected")


def _gone(element):
    """Return a wait condition that holds once the element has left the page."""

    def gone(_):
        try:
            element.is_enabled()
            return False
        except exceptions.StaleElementReferenceException:
            return True

    return gone


def _check_period(start, end):
    for value in (start, end):
        if isinstance(value, datetime.datetime) or not isinstance(value, datetime.date):
            raise InquiryError("start and end must be dates")
    if start > end:
        raise InquiryError("start must not be after end")


def _form_selects(driver):
    selects = {}
    for name in _PERIOD_FIELDS + ("max_cnt",):
        found = [element for element in driver.find_elements(By.NAME, name) if element.is_displayed()]
        if len(found) != 1 or found[0].tag_name != "select":
            raise InquiryError("The trade history form is not the surveyed one")
        selects[name] = Select(found[0])
    return selects


def _choose_most_rows(select):
    counts = [(int(re.sub(r"\D", "", option.text)), option) for option in select.options if re.search(r"\d", option.text)]
    if not counts:
        raise InquiryError("The number of rows per page cannot be chosen")
    max(counts, key=lambda pair: pair[0])[1].click()


def _inquiry_button(driver):
    buttons = [button for button in driver.find_elements(By.CSS_SELECTOR, "input[type='submit'][name='ACT_search']")
               if button.is_displayed() and button.get_attribute("value") == "照会"]
    if len(buttons) != 1:
        raise InquiryError("The inquiry button of the trade history is not the surveyed one")
    return buttons[0]


def query_trade_history(driver, start, end, timeout=20):
    """On the shown trade history form, ask for the executions from start to end (dates), the most rows per page."""
    _check_period(start, end)
    try:
        WebDriverWait(driver, timeout).until(lambda browser: browser.find_elements(By.NAME, "ref_to_dd"))
        selects = _form_selects(driver)
        for prefix, day in (("ref_from", start), ("ref_to", end)):
            for part, value in (("yyyy", day.year), ("mm", day.month), ("dd", day.day)):
                _choose(selects[f"{prefix}_{part}"], value, part)
        _choose_most_rows(selects["max_cnt"])
        button = _inquiry_button(driver)
        button.click()
        WebDriverWait(driver, timeout).until(_gone(button))
        # Without a table the result may be "no executions", whose message has not been surveyed.
        try:
            WebDriverWait(driver, timeout, ignored_exceptions=(exceptions.StaleElementReferenceException,)).until(
                lambda browser: browser.find_elements(By.XPATH, _HISTORY_TABLE))
        except exceptions.TimeoutException:
            raise InquiryError("The trade history shows no execution table; an empty result has not been surveyed") from None
    except exceptions.TimeoutException:
        raise InquiryError("The trade history did not answer the inquiry") from None
    except exceptions.WebDriverException as error:
        raise InquiryError(f"The trade history could not be asked: {type(error).__name__}") from None
