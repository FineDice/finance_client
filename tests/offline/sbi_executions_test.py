"""Offline checks of reading executions, on mock pages shaped like the surveyed SBI screens."""

import datetime
import sys
import unittest
from pathlib import Path
from urllib.parse import quote

from selenium import webdriver

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src/finance_client/sbi/sbi_util"))
from sbi_util import executions  # noqa: E402
from sbi_util.inquiry import InquiryError  # noqa: E402

HISTORY_HEADER = ("<tr id='tr_a_color'><td><a><font>約定日</font></a></td><td>銘柄<br>コード 市場</td><td><a><font>取引<br>預り</font></a></td>"
                  "<td>約定数量<br>約定単価</td><td>手数料等<br>税額</td><td>受渡金額<br><a><font>受渡日</font></a></td><td>株価<br>チャート</td></tr>")


def history_row(date="2026/12/01", security="架空商事<br>1111 東証(外)", account="特定/ --", trade="株式現物買",
                amounts="100<br>1,234", costs="--<br>--", settles="2026/12/03", total="123,400"):
    return (f"<tr><td>{date}</td><td>{security}</td><td>{account}<font>{trade}</font><br></td><td>{amounts}</td><td>{costs}</td>"
            f"<td><div>{settles}</div><b>{total}</b></td><td><a>チャート</a></td></tr>")


FUND = history_row(security="架空ファンド", account="NISA(つ)/ --", trade="投信金額買付", amounts="10,000<br>12,345")

TODAY_HEADER = ("<tr><td>銘柄</td><td>取引<br>預り区分</td><td>約定日<br>受渡日</td><td>株数</td><td>約定単価</td><td>手数料/諸経費</td>"
                "<td>課税額/非課税</td><td>受渡金額/決済損益</td><td>詳細</td></tr>")


def today_row(side="現物売", price="1,234.5", amount="123,450 (--)"):
    return (f"<tr><td>1111<a>架空商事</a></td><td>特定<font>{side}</font></td><td>26/12/08<br>26/12/10</td><td>100</td>"
            f"<td>{price}</td><td>0</td><td>--</td><td>{amount}</td><td>詳細</td></tr>")


class ExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        options = webdriver.ChromeOptions()
        options.add_argument("--headless=new")
        cls.browser = webdriver.Chrome(options=options)
        cls.browser.execute_cdp_cmd("Network.enable", {})
        cls.browser.execute_cdp_cmd("Network.setBlockedURLs", {"urls": ["http://*", "https://*"]})

    @classmethod
    def tearDownClass(cls):
        cls.browser.quit()

    def show(self, html):
        self.browser.get("data:text/html;charset=utf-8," + quote("<meta charset='utf-8'>" + html))

    def history(self, rows, shown=None, extra=""):
        count = len(rows) if shown is None else shown
        self.show(f"{extra}<table><tr><td>約定日 / 期間</td><td>1~{count}件</td></tr></table>"
                  f"<table><tr><td><table><tbody>{HISTORY_HEADER}{''.join(rows)}</tbody></table></td></tr></table>")
        return executions.read_trade_history(self.browser)

    def test_stock_executions_are_read_and_fund_rows_skipped(self):
        found = self.history([history_row(), FUND, history_row(date="26/12/02", trade="株式現物売", amounts="200<br>987.5",
                                                               costs="55<br>11", total="--")])
        self.assertEqual(found, [
            executions.Execution(datetime.date(2026, 12, 1), "1111", "架空商事", "現物買", "特定/ --", 100, 1234.0,
                                 datetime.date(2026, 12, 3), 123400.0, "東証(外)", None, None),
            executions.Execution(datetime.date(2026, 12, 2), "1111", "架空商事", "現物売", "特定/ --", 200, 987.5,
                                 datetime.date(2026, 12, 3), None, "東証(外)", 55.0, 11.0)])

    def test_an_unknown_or_unreadable_history_row_stops_the_read(self):
        for name, row in (("unknown trade", history_row(trade="株式信用買")), ("no code", history_row(security="架空商事<br>東証")),
                          ("two quantities", history_row(amounts="100 200<br>1,234")), ("bad date", history_row(date="2026/13/01")),
                          ("missing cell", history_row().replace("<td><a>チャート</a></td>", ""))):
            with self.subTest(name), self.assertRaises(InquiryError):
                self.history([row])

    def test_a_partial_history_is_not_returned(self):
        with self.assertRaises(InquiryError):
            self.history([history_row()], shown=2)
        with self.assertRaises(InquiryError):
            self.history([history_row()], extra="<a>次へ</a>")
        with self.assertRaises(InquiryError):
            self.show(HISTORY_HEADER)
            executions.read_trade_history(self.browser)

    def today(self, rows):
        self.show(f"<table><tbody><tr><td><table><tbody>{TODAY_HEADER}{''.join(rows)}</tbody></table></td></tr></tbody></table>")
        return executions.read_today_executions(self.browser)

    def test_today_executions_are_read(self):
        self.assertEqual(self.today([today_row()]), [
            executions.Execution(datetime.date(2026, 12, 8), "1111", "架空商事", "現物売", "特定", 100, 1234.5,
                                 datetime.date(2026, 12, 10), 123450.0, None, 0.0, None)])

    def test_unreadable_or_empty_today_lists_stop_the_read(self):
        for name, rows in (("no rows", []), ("margin", [today_row(side="信用新規買")]), ("price", [today_row(price="--")]),
                           ("amount", [today_row(amount="123,450")])):
            with self.subTest(name), self.assertRaises(InquiryError):
                self.today(rows)

    FORM = ("<form onsubmit=\"event.preventDefault(); window.asked = [...document.querySelectorAll('select')].map(s => s.value);"
            " setTimeout(() => document.body.innerHTML = window.result, 50);\">"
            + "".join(f"<select name='{name}'>{options}</select>" for name, options in (
                ("ref_from_yyyy", "<option>2025</option><option>2026</option>"),
                ("ref_from_mm", "".join(f"<option value='{m:02d}'>{m:02d}</option>" for m in range(1, 13))),
                ("ref_from_dd", "".join(f"<option>{d}</option>" for d in range(1, 32))),
                ("ref_to_yyyy", "<option>2025</option><option>2026</option>"),
                ("ref_to_mm", "".join(f"<option value='{m:02d}'>{m:02d}</option>" for m in range(1, 13))),
                ("ref_to_dd", "".join(f"<option>{d}</option>" for d in range(1, 32))),
                ("max_cnt", "<option>20</option><option>200</option><option>50</option>")))
            + "<input type='submit' name='ACT_search' value='照会'><input type='submit' name='other' value='別'></form>")

    def test_the_period_is_asked_with_the_most_rows_per_page(self):
        self.show(self.FORM)
        self.browser.execute_script("window.result = arguments[0];", f"<table><tbody>{HISTORY_HEADER}</tbody></table>")
        executions.query_trade_history(self.browser, datetime.date(2025, 11, 3), datetime.date(2026, 2, 28), timeout=3)
        # the result replaced the form; the values were recorded on submission
        self.assertEqual(self.browser.execute_script("return window.asked"), ["2025", "11", "3", "2026", "02", "28", "200"])

    def test_a_result_without_a_table_or_a_wrong_period_is_reported(self):
        self.show(self.FORM)
        self.browser.execute_script("window.result = '<p>該当なし</p>';")
        with self.assertRaisesRegex(InquiryError, "empty result"):
            executions.query_trade_history(self.browser, datetime.date(2026, 1, 1), datetime.date(2026, 1, 2), timeout=2)
        for start, end in ((datetime.date(2024, 1, 1), datetime.date(2026, 1, 1)), (datetime.date(2026, 2, 1), datetime.date(2026, 1, 1)),
                           (datetime.datetime(2026, 1, 1), datetime.date(2026, 1, 2))):
            with self.subTest(start=start), self.assertRaises(InquiryError):
                self.show(self.FORM)
                executions.query_trade_history(self.browser, start, end, timeout=2)

    def test_only_a_unique_shown_link_is_followed(self):
        self.show("<a onclick=\"document.body.innerHTML='<p>opened</p>'\">取引履歴</a>")
        self.assertIsNone(executions.follow_link(self.browser, "取引履歴", timeout=2))
        self.assertEqual(self.browser.find_element("tag name", "body").text, "opened")
        for html in ("<a>取引履歴</a><a>取引履歴</a>", "<a style='display:none'>取引履歴</a>", "<a>取引履歴</a>"):
            with self.subTest(html), self.assertRaises(InquiryError):
                self.show(html)
                executions.follow_link(self.browser, "取引履歴", timeout=1)


if __name__ == "__main__":
    unittest.main()
