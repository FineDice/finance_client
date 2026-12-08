"""After one manual login, check the SBI inquiries and dry runs and save the screens. No order is placed or changed."""

# What it presses: the menu links used by the inquiries, the "訂正" link of listed orders (it only opens the
# input screen), for --sell-code the sell link, for --sell-code and --modify the link to the confirmation
# screen, and for --executions the links "当日約定一覧", "約定状況" and "取引履歴". It never presses a button
# which places, changes or cancels an order. The printed summary holds no account values.

import argparse
from collections import Counter
import datetime
import math
from pathlib import Path
import re
import sys

from selenium.common import exceptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait


ROOT = Path(__file__).resolve().parents[1]
# Use this checkout, even when another one is installed in editable mode.
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "samples"))

from finance_client.sbi.sbi_util.sbi_util.env import load_sbi_env  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.inquiry import Holding, InquiryError, Order  # noqa: E402,F401
from finance_client.sbi.sbi_util.sbi_util.order_forms import OrderFormError, UnverifiedConfirmation, read_confirmation  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.read_recovery import normalize  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.rpa import STOCK  # noqa: E402
from finance_client.sbi.sbi_util.sbi_util.screen_survey import capture  # noqa: E402
from sbi_screen_survey import save  # noqa: E402


_MODIFY_NAMES = {"通常注文": "modify_normal", "逆指値注文": "modify_stop", "OCO注文": "modify_oco"}
_ACCOUNT = "特定預り"


def masked(text):
    """Hide every number, e.g. prices, of a text which is otherwise public wording."""
    return re.sub(r"[0-9][0-9,.]*", "#", str(text))


def _modify_links(driver):
    links = driver.find_elements(By.XPATH, "//table[contains(@class,'seeds-complex-table')]/tbody/tr/td//a[normalize-space()='訂正']")
    return [link for link in links if link.is_displayed()]


def open_modify_screens(driver, reopen, snapshot, timeout=20):
    """From the shown order inquiry, open the modification input of one order of each type and save it.

    Only "訂正" links inside the order table are pressed, and nothing on the screens they open.
    reopen() must show the order inquiry again. Returns the names of the saved screens.
    """
    saved = []
    try:
        count = len(_modify_links(driver))
        moved = False
        for index in range(count):
            if moved:
                if not reopen():
                    raise InquiryError("The order inquiry could not be shown again")
                moved = False
            links = WebDriverWait(driver, timeout).until(lambda browser: _modify_links(browser))
            if len(links) != count:
                raise InquiryError("The order list changed while its screens were being saved")
            kind = normalize(links[index].find_element(By.XPATH, "./ancestor::tr[1]/td[3]").text)
            name = _MODIFY_NAMES.get(kind, "modify_ifdoco" if "IFD" in kind else "modify_other")
            if name in saved:
                continue
            links[index].click()
            moved = True
            WebDriverWait(driver, timeout, ignored_exceptions=(exceptions.StaleElementReferenceException,)).until(
                lambda browser: any(normalize(h.text) == "注文訂正" for h in browser.find_elements(By.TAG_NAME, "h2")))
            snapshot(name)
            saved.append(name)
        if moved:  # don't leave the browser on an input screen
            reopen()
    except exceptions.WebDriverException as error:
        raise InquiryError(f"A modification screen could not be opened: {type(error).__name__}") from None
    return saved


# Screens which may show executions: the link text, the saved name and the page which has the link. The trade
# history is last, so that the browser stays on it for the manual step.
_EXECUTION_SCREENS = (("当日約定一覧", "executions_today", "orders"), ("約定状況", "executions_status", "orders"),
                      ("取引履歴", "executions_history", "holdings"))


def _shown_text(driver):
    return driver.find_element(By.TAG_NAME, "body").text


def _settle(driver, timeout):
    """Wait until the page shows text which has stopped changing; some screens fill their tables later."""
    # A page which keeps changing (for example with moving prices) is accepted after the timeout.
    previous = []

    def unchanged(browser):
        if browser.execute_script("return document.readyState") != "complete":
            return False
        previous.append(_shown_text(browser))
        return len(previous) > 1 and previous[-1] != "" and previous[-1] == previous[-2]

    try:
        WebDriverWait(driver, timeout, poll_frequency=1, ignored_exceptions=(exceptions.StaleElementReferenceException,
                                                                             exceptions.NoSuchElementException)).until(unchanged)
    except exceptions.TimeoutException:
        if not previous or previous[-1] == "":
            raise InquiryError("The screen opened by the link stayed empty") from None


def _open_screen(driver, text, snapshot, name, timeout):
    """Press the only shown link with this text, save the screen it opens, and close what it opened.

    The screen may be a new page, a new window or a dialog shown over the same page.
    """
    # A dialog over the page would cover the links of the next step, so the page is then loaded again by its
    # address. That only reads the page again: inquiry pages place nothing.
    links = [link for link in driver.find_elements(By.TAG_NAME, "a") if link.is_displayed() and normalize(link.text) == text]
    if len(links) != 1:
        raise InquiryError(f"The screen does not have exactly one shown link: {text}")
    original, windows, url, before = driver.current_window_handle, driver.window_handles, driver.current_url, _shown_text(driver)
    links[0].click()
    overlay = []

    def moved(browser):
        if len(browser.window_handles) > len(windows) or browser.current_url != url:
            return True
        try:
            links[0].is_enabled()
        except exceptions.StaleElementReferenceException:
            return True
        if _shown_text(browser) != before:  # a dialog or a panel was shown over the same page
            overlay.append(True)
            return True
        return False

    WebDriverWait(driver, timeout, ignored_exceptions=(exceptions.StaleElementReferenceException,)).until(moved)
    opened = [window for window in driver.window_handles if window not in windows]
    try:
        if opened:
            driver.switch_to.window(opened[0])
        _settle(driver, timeout)
        snapshot(name)
    finally:
        if opened:
            for window in opened:
                driver.switch_to.window(window)
                driver.close()
            driver.switch_to.window(original)
        elif overlay:
            driver.get(url)


def open_execution_screens(driver, reopen, report, snapshot, timeout=20):
    """Open each screen which may show executions and save it. Returns True if all of them were saved."""
    # Only the links named in _EXECUTION_SCREENS are pressed. reopen(page) must show the page which has the link.
    succeeded = True
    for text, name, page in _EXECUTION_SCREENS:
        try:
            if not reopen(page):
                raise InquiryError("The page which has the link could not be shown")
            _open_screen(driver, text, snapshot, name, timeout)
            report(f"{text}の画面の保存: 成功")
        except InquiryError as error:
            succeeded = False
            report(f"{text}の画面の保存: 失敗: {error}")
        except Exception as error:  # messages from the browser may contain account data
            succeeded = False
            report(f"{text}の画面の保存: 失敗: {type(error).__name__}")
    return succeeded


def _attempt(report, label, action):
    """Run a step and report its failure. Returns (succeeded, result)."""
    try:
        return True, action()
    except (InquiryError, OrderFormError) as error:  # these messages hold no account values
        report(f"{label}: 失敗: {error}")
    except Exception as error:  # messages from the browser may contain account data
        report(f"{label}: 失敗: {type(error).__name__}")
    return False, None


def _report_orders(report, orders):
    report(f"注文照会: 成功 {len(orders)}件")
    for item in orders:
        line = f"  {item.order_type} / {item.side} / {item.status}"
        if item.condition_detail is not None:
            line += f" / 条件の行: {masked(item.condition_detail)} / 発動価格の読取: {'可' if item.trigger_price is not None else '不可'}"
        report(line)


def _report_rows(report, confirmation, shown, *title):
    """Report the labels of a table of an unverified confirmation, and the chosen values with numbers hidden."""
    read, rows = _attempt(report, "  確認画面の読取", lambda: confirmation(*title))
    if read:
        report("  項目: " + " / ".join(rows))
        for key, value in rows.items():
            if shown(key, value):
                report(f"  {key}: {masked(value)}")


def _dry_runs(stock, args, holdings, report, snapshot, confirmation):
    matching = [item for item in holdings or [] if item.code == args.sell_code and item.account == _ACCOUNT]
    if len(matching) != 1:
        report("発注準備: 実行しません。指定した銘柄の特定預りの保有を1件確認できませんでした。")
        return False
    price = matching[0].current_price
    step = 10 if price >= 1000 else 1  # whole multiples which are valid price ticks
    stop = math.floor(price * 0.93 / step) * step
    profit = math.ceil(price * 1.07 / step) * step
    if stop <= 0:
        report("発注準備: 実行しません。株価が低すぎて確認用の価格を作れません。")
        return False
    succeeded = True
    runs = (("逆指値の売り", "stop_confirm", lambda: stock.place_stop_sell(args.sell_code, args.quantity, stop, submit=False)),
            ("OCOの売り", "oco_confirm", lambda: stock.place_oco_sell(args.sell_code, args.quantity, profit, stop, submit=False)))
    for label, name, run in runs:
        try:
            run()
            report(f"{label}の準備: 確認画面の照合に成功（発注していません）")
        except UnverifiedConfirmation as error:
            succeeded = False
            report(f"{label}の準備: 確認画面まで到達、未照合（発注していません）: {error}")
            _report_rows(report, confirmation, lambda _, value: "現在値が" in value)
        except OrderFormError as error:
            succeeded = False
            report(f"{label}の準備: 中止（発注していません）: {error}")
        except Exception as error:
            succeeded = False
            report(f"{label}の準備: 失敗: {type(error).__name__}。注文照会で注文の有無を確認してください。")
        _attempt(report, f"{label}の画面の保存", lambda: snapshot(name))
    return succeeded


def _below(price):
    """Return the next whole check price below price. Whole multiples are valid price ticks."""
    step = 10 if price > 1000 else 1
    return (math.ceil(price / step) - 1) * step


def _changed_prices(order):
    """Return slightly lower stop prices (and a higher take profit) for a listed sell order, or None."""
    if order.trigger_price is None or order.trigger_direction != "以下":
        return None
    if order.triggered_order == "成行":
        limit = None
    elif order.triggered_price is not None:
        limit = _below(order.triggered_price)
    else:
        return None
    prices = [_below(order.trigger_price), limit]
    if order.order_type == "OCO注文":
        if order.price is None:
            return None
        step = 10 if order.price >= 1000 else 1
        prices.insert(0, (math.floor(order.price / step) + 1) * step)
    return prices if all(price is None or price > 0 for price in prices) else None


def _modifications(stock, orders, report, snapshot, confirmation):
    """Fill a change of one listed stop sell and OCO sell up to the confirmation screen. Nothing is changed."""
    succeeded = True
    runs = (("逆指値の訂正", "逆指値注文", "modify_stop_confirm", stock.modify_stop_sell),
            ("OCOの訂正", "OCO注文", "modify_oco_confirm", stock.modify_oco_sell))
    for label, order_type, name, change in runs:
        order = next((item for item in orders if item.order_type == order_type and item.side == "現物売"), None)
        prices = None if order is None else _changed_prices(order)
        if prices is None:
            succeeded = False
            reason = f"現物売の{order_type}がありません" if order is None else "現在の条件を読み取れないか、確認用の価格を作れません"
            report(f"{label}: 実行しません。{reason}。")
            continue
        try:
            change(order.order_id, *prices, submit=False)
            report(f"{label}: 確認画面の照合に成功（訂正していません）")
        except UnverifiedConfirmation as error:
            succeeded = False
            report(f"{label}: 確認画面まで到達、未照合（訂正していません）: {error}")
            _report_rows(report, confirmation, lambda _, value: "現在値が" in value)
            # This table holds only the new conditions, prices and the period.
            _report_rows(report, confirmation, lambda key, _: "訂正" in key or key == "期間", "訂正注文内容")
        except OrderFormError as error:
            succeeded = False
            report(f"{label}: 中止（訂正していません）: {error}")
        except Exception as error:
            succeeded = False
            report(f"{label}: 失敗: {type(error).__name__}。注文照会で注文の内容を確認してください。")
        _attempt(report, f"{label}の画面の保存", lambda: snapshot(name))
    return succeeded


def _report_executions(report, label, found):
    report(f"{label}: 成功 {len(found)}件")
    for side, count in sorted(Counter(item.side for item in found).items()):
        report(f"  {side}: {count}件")


def _read_executions(stock, report, snapshot, days=30):
    """Read today's executions and the stock executions of the last days. Prints counts only."""
    today = datetime.date.today()
    read_today, found = _attempt(report, "当日約定一覧の読取", stock.list_today_executions)
    if read_today:
        _report_executions(report, "当日約定一覧の読取", found)
    read_history, found = _attempt(report, "取引履歴の読取", lambda: stock.list_executions(today - datetime.timedelta(days=days), today))
    if read_history:
        _report_executions(report, f"取引履歴の読取（{days}日）", found)
    saved = _attempt(report, "取引履歴（照会後）の画面の保存", lambda: snapshot("executions_history_shown"))[0]
    return read_today and read_history and saved


def run(stock, args, report, snapshot, modify, confirmation, executions=None):
    """Run every step, continuing after a failure. Returns True if all of them succeeded."""
    read_holdings_ok, holdings = _attempt(report, "保有照会", stock.list_holdings)
    if read_holdings_ok:
        report(f"保有照会: 成功 {len(holdings)}件")
    succeeded = read_holdings_ok & _attempt(report, "保有画面の保存", lambda: snapshot("holdings"))[0]

    read_orders_ok, orders = _attempt(report, "注文照会", stock.list_orders)
    if read_orders_ok:
        _report_orders(report, orders)
    saved, _ = _attempt(report, "注文照会画面の保存", lambda: snapshot("orders"))
    opened, names = _attempt(report, "訂正画面の保存", modify)
    if opened:
        report("訂正画面の保存: " + (", ".join(names) if names else "なし（表示中の一覧に訂正できる注文がありません）"))
    succeeded &= read_orders_ok & saved & opened

    if args.executions:
        ran, all_saved = _attempt(report, "約定の画面の保存", executions)
        read = _read_executions(stock, report, snapshot)
        succeeded &= ran and bool(all_saved) and read

    if args.modify:
        if read_orders_ok:
            succeeded &= _modifications(stock, orders, report, snapshot, confirmation)
        else:
            succeeded = False
            report("訂正: 実行しません。注文照会を読み取れませんでした。")
    if args.sell_code:
        succeeded &= _dry_runs(stock, args, holdings, report, snapshot, confirmation)
    else:
        report("発注準備: --sell-code がないため実行していません。")
        if not args.modify:
            return bool(succeeded)
    # Leave the confirmation screen, and make sure that no order appeared, disappeared or changed.
    read_after, after = _attempt(report, "実行後の注文照会", stock.list_orders)
    _attempt(report, "実行後の画面の保存", lambda: snapshot("orders_after"))
    if not (read_orders_ok and read_after):
        report("実行の前後の比較ができません。注文照会の画面で、意図しない注文がないか確認してください。")
        return False
    # Every field of an Order is compared (none holds a moving market price); the order of the rows is not.
    if Counter(orders) != Counter(after):
        report("注意: 注文の一覧か内容が変わりました。注文照会の画面で内容を確認してください。")
        return False
    report("注文の一覧と内容は実行の前後で変わっていません。")
    return bool(succeeded)


def parse(argv=None):
    parser = argparse.ArgumentParser(description="手動ログイン後に、照会・画面の保存・発注準備の確認をまとめて実行します（発注しません）")
    parser.add_argument("--env-file", help="Chromeの設定と取引パスワードを読む.env")
    parser.add_argument("--sell-code", help="逆指値とOCOの売りを確認画面まで準備する保有銘柄のコード。省略すると準備しません")
    parser.add_argument("--quantity", type=int, default=100, help="発注準備の株数（既定100）")
    parser.add_argument("--modify", action="store_true",
                        help="一覧の現物売の逆指値とOCOを1件ずつ、確認画面まで訂正を入力して照合します（訂正は確定しません）")
    parser.add_argument("--executions", action="store_true",
                        help="当日約定一覧・約定状況・取引履歴の画面を保存し、当日と過去30日の約定を読み取ります（参照のみ）")
    return parser.parse_args(argv)


def main():
    args = parse()
    if args.env_file:
        if not Path(args.env_file).is_file():
            sys.exit("--env-file のファイルがありません")
        load_sbi_env(args.env_file)
    directory = ROOT / "logs" / "sbi_screen_survey"
    stock = STOCK(read_only=not (args.sell_code or args.modify), auto_login=False)
    try:
        input("開いたChromeで手動でログインし、ログイン後の画面が表示されたらEnter: ")
        driver = getattr(stock.driver, "raw_driver", stock.driver)

        def snapshot(name):
            save(directory, f"{name}_auto", capture(driver))

        pages = {"orders": stock.open_ordered_position_page, "holdings": stock.open_position_page}
        succeeded = run(stock, args, report=print, snapshot=snapshot,
                        modify=lambda: open_modify_screens(driver, stock.open_ordered_position_page, snapshot),
                        confirmation=lambda *title: read_confirmation(driver, *title),
                        executions=lambda: open_execution_screens(driver, lambda page: pages[page](), print, snapshot))
        print(f"画面の構造の保存先: {directory}")
        input("Enterで終了します。画面の発注・訂正・取消のボタンは押さないでください: ")
    finally:
        stock.driver.quit()
        del stock.driver
    sys.exit(0 if succeeded else 1)


if __name__ == "__main__":
    main()
