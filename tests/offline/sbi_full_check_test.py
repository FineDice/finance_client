"""Offline checks of the one-command SBI check: what it presses, what it prints and what it requests."""

import sys
import unittest
from dataclasses import fields, replace
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

from selenium import webdriver

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "samples"))
import sbi_full_check as sample  # noqa: E402  (adds this checkout's src to sys.path)

Holding, Order = sample.Holding, sample.Order


def order(order_id, order_type, detail=None, status="注文中"):
    return Order(order_id, status, order_type, "9999", "架空商事", "現物売", "特定 / A", "26/11/30", "26/12/18", 100, 100, "指値", 1234.0,
                 detail)


def holding(price=1234.0, code="9999", account="特定預り"):
    return Holding(code, "架空商事", 300, 0, 1000.0, price, account)


def client(orders=None, holdings=None):
    stock = Mock()
    stock.list_holdings.return_value = [holding()] if holdings is None else holdings
    stock.list_orders.return_value = [] if orders is None else orders
    stock.list_today_executions.return_value = []
    stock.list_executions.return_value = []
    stock.place_stop_sell.return_value = Mock(rows={})
    stock.place_oco_sell.return_value = Mock(rows={})
    return stock


class RunTests(unittest.TestCase):
    def run_check(self, stock, arguments=(), modify=None, confirmation=None):
        self.output, self.snapshots = [], []
        return sample.run(stock, sample.parse(list(arguments)), report=self.output.append, snapshot=self.snapshots.append,
                          modify=modify or (lambda: []), confirmation=confirmation or (lambda: {}))

    def text(self):
        return "\n".join(self.output)

    def test_without_a_sell_code_only_reads_are_made(self):
        stock = client([order("1", "OCO注文", "現在値が900円以下になった時点で800円に訂正")])
        modify = Mock(return_value=["modify_oco"])
        self.assertTrue(self.run_check(stock, modify=modify))
        self.assertEqual({name for name, _, _ in stock.method_calls}, {"list_holdings", "list_orders"})
        modify.assert_called_once()
        self.assertEqual(self.snapshots, ["holdings", "orders"])
        self.assertIn("現在値が#円以下になった時点で#円に訂正", self.text())

    def test_output_holds_no_account_values(self):
        stock = client([order("123456", "OCO注文", "現在値が987円以下になった時点で成行に訂正")], [holding(2468.0)])
        self.run_check(stock, ["--sell-code", "9999"])
        for private in ("9999", "架空商事", "123456", "987", "2468", "1234"):
            with self.subTest(private=private):
                self.assertNotIn(private, self.text())

    def test_dry_runs_use_prices_around_the_current_price_and_never_submit(self):
        for price, stop, profit in ((1234.0, 1140, 1330), (168.7, 156, 181)):
            with self.subTest(price=price):
                stock = client(holdings=[holding(price)])
                self.assertTrue(self.run_check(stock, ["--sell-code", "9999"]))
                stock.place_stop_sell.assert_called_once_with("9999", 100, stop, submit=False)
                stock.place_oco_sell.assert_called_once_with("9999", 100, profit, stop, submit=False)
                self.assertEqual(self.snapshots, ["holdings", "orders", "stop_confirm", "oco_confirm", "orders_after"])
                self.assertIn("注文の一覧と内容は実行の前後で変わっていません", self.text())

    def test_a_changed_order_list_is_reported_loudly(self):
        first, second = order("1", "通常注文"), order("2", "通常注文")
        for name, before, after in (("new", [], [first]), ("gone", [first], []), ("replaced", [first], [second]),
                                    ("listed twice", [first], [first, first])):
            with self.subTest(name):
                stock = client()
                stock.list_orders.side_effect = [before, after]
                self.assertFalse(self.run_check(stock, ["--sell-code", "9999"]))
                self.assertIn("注文の一覧か内容が変わりました", self.text())
                self.assertNotIn("変わっていません", self.text())

    def test_a_change_in_any_field_of_a_listed_order_is_reported(self):
        before = order("1", "OCO注文", "現在値が900円以下になった時点で800円に訂正")
        for field in fields(Order):
            with self.subTest(field.name):
                stock = client()
                stock.list_orders.side_effect = [[before], [replace(before, **{field.name: "changed"})]]
                self.assertFalse(self.run_check(stock, ["--sell-code", "9999"]))
                self.assertIn("注文の一覧か内容が変わりました", self.text())

    def test_the_same_orders_in_another_row_order_are_unchanged(self):
        first, second = order("1", "通常注文"), order("2", "通常注文")
        stock = client()
        stock.list_orders.side_effect = [[first, second], [replace(second), replace(first)]]
        self.assertTrue(self.run_check(stock, ["--sell-code", "9999"]))
        self.assertIn("変わっていません", self.text())

    def test_the_order_list_is_not_called_unchanged_if_it_cannot_be_read(self):
        stock = client()
        stock.list_orders.side_effect = [sample.InquiryError("unsurveyed rows"), []]
        self.assertFalse(self.run_check(stock, ["--sell-code", "9999"]))
        self.assertNotIn("変わっていません", self.text())
        self.assertIn("注文照会の画面で", self.text())

    def test_an_unverified_confirmation_reports_the_masked_condition(self):
        stock = client()
        stock.place_stop_sell.side_effect = sample.UnverifiedConfirmation("another stop condition")
        rows = {"取引": "現物売", "株数": "100株", "条件": "現在値が1,140円以下になれば成行で執行"}
        self.assertFalse(self.run_check(stock, ["--sell-code", "9999"], confirmation=lambda: rows))
        self.assertIn("another stop condition", self.text())
        self.assertIn("現在値が#円以下になれば成行で執行", self.text())
        self.assertIn("取引 / 株数 / 条件", self.text())
        self.assertNotIn("1,140", self.text())
        stock.place_oco_sell.assert_called_once()  # one failure does not stop the other checks

    def test_no_dry_run_without_a_specific_account_holding(self):
        for holdings in ([], [holding(code="1111")], [holding(account="一般預り")]):
            with self.subTest(holdings=holdings):
                stock = client(holdings=holdings)
                self.assertFalse(self.run_check(stock, ["--sell-code", "9999"]))
                stock.place_stop_sell.assert_not_called()
                stock.place_oco_sell.assert_not_called()

    def test_failures_show_only_the_kind_of_unexpected_errors(self):
        stock = client()
        stock.list_holdings.side_effect = RuntimeError("private-page-content")
        stock.list_orders.side_effect = RuntimeError("private-page-content")
        self.assertFalse(self.run_check(stock))
        self.assertIn("RuntimeError", self.text())
        self.assertNotIn("private", self.text())


class ModificationTests(unittest.TestCase):
    def listed(self, order_id, order_type, trigger, triggered="成行", price=1300.0, side="現物売", direction="以下"):
        limit = None if triggered == "成行" else float(triggered.rstrip("円"))
        return replace(order(order_id, order_type, "条件"), side=side, price=price, trigger_price=trigger,
                       trigger_direction=direction, triggered_order=triggered, triggered_price=limit)

    def run_check(self, stock, arguments=("--modify",)):
        self.output, self.snapshots = [], []
        return sample.run(stock, sample.parse(list(arguments)), report=self.output.append, snapshot=self.snapshots.append,
                          modify=lambda: [], confirmation=self.confirmation)

    def confirmation(self, title="ご注文内容"):
        if title == "訂正注文内容":
            return {"訂正価格": "現在値が899円以下になった時点で成行で執行", "期間": "2026/12/01"}
        return {"銘柄": "架空商事", "価格": "現在値が900円以下になった時点で成行で執行"}

    def test_one_sell_order_of_each_type_is_changed_slightly_and_never_submitted(self):
        stock = client([self.listed("1", "逆指値注文", 900.0, side="現物買"), self.listed("2", "逆指値注文", 900.0),
                        self.listed("3", "OCO注文", 1200.0, "1100円")])
        self.assertTrue(self.run_check(stock))
        stock.modify_stop_sell.assert_called_once_with("2", 899, None, submit=False)
        stock.modify_oco_sell.assert_called_once_with("3", 1310, 1190, 1090, submit=False)
        stock.place_stop_sell.assert_not_called()
        stock.place_oco_sell.assert_not_called()
        self.assertEqual(self.snapshots, ["holdings", "orders", "modify_stop_confirm", "modify_oco_confirm", "orders_after"])
        text = "\n".join(self.output)
        self.assertEqual(text.count("確認画面の照合に成功（訂正していません）"), 2)
        self.assertIn("注文の一覧と内容は実行の前後で変わっていません", text)
        for private in ("899", "1310", "1190", "1090"):
            self.assertNotIn(private, text)

    def test_orders_without_usable_prices_are_not_opened(self):
        for name, listed in (("none", []), ("buy only", [self.listed("1", "逆指値注文", 900.0, side="現物買")]),
                             ("trigger not read", [order("1", "逆指値注文", "条件")]),
                             ("upward trigger", [self.listed("1", "逆指値注文", 900.0, direction="以上")]),
                             ("price too low", [self.listed("1", "逆指値注文", 1.0)])):
            with self.subTest(name):
                stock = client(listed)
                self.assertFalse(self.run_check(stock))
                stock.modify_stop_sell.assert_not_called()
                stock.modify_oco_sell.assert_not_called()

    def test_a_failed_change_is_reported_and_its_screen_saved(self):
        stock = client([self.listed("1", "逆指値注文", 900.0), self.listed("2", "OCO注文", 900.0)])
        stock.modify_stop_sell.side_effect = RuntimeError("private-page-content")
        self.assertFalse(self.run_check(stock))
        self.assertIn("modify_stop_confirm", self.snapshots)
        stock.modify_oco_sell.assert_called_once()
        self.assertNotIn("private", "\n".join(self.output))

    def test_an_unverified_change_fails_and_reports_the_new_conditions_without_numbers(self):
        stock = client([self.listed("1", "逆指値注文", 900.0)])
        stock.modify_stop_sell.side_effect = sample.UnverifiedConfirmation("another stop condition")
        self.assertFalse(self.run_check(stock))
        text = "\n".join(self.output)
        self.assertIn("未照合（訂正していません）: another stop condition", text)
        self.assertIn("訂正価格: 現在値が#円以下になった時点で成行で執行", text)
        self.assertIn("期間: #/#/#", text)
        for private in ("899", "900", "架空商事"):
            self.assertNotIn(private, text)

    def test_nothing_is_changed_if_the_order_list_cannot_be_read(self):
        stock = client()
        stock.list_orders.side_effect = [sample.InquiryError("unsurveyed rows"), []]
        self.assertFalse(self.run_check(stock))
        stock.modify_stop_sell.assert_not_called()


class ModifyScreenTests(unittest.TestCase):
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

    def show_orders(self, types, heading="注文訂正"):
        rows = ""
        for index, kind in enumerate(types):
            # Choosing "訂正" shows the modification input; "取消" would show another screen.
            link = "<a onclick=\"document.body.innerHTML='<h2>{}</h2><p>row {}</p>'\">{}</a>"
            rows += (f"<tr><td>{index}</td><td>注文中</td><td>{kind}</td><td></td><td></td><td><p>"
                     + link.format("注文取消", index, "取消") + "</p><p>" + link.format(heading, index, "訂正") + "</p></td></tr>"
                     "<tr><td></td><td></td><td></td><td></td><td></td></tr>")
        html = f"<meta charset='utf-8'><a>注文照会(取消・訂正)</a><a>訂正</a><table class='seeds-complex-table'><tbody>{rows}</tbody></table>"
        self.browser.get("data:text/html;charset=utf-8," + quote(html))

    def test_one_modification_screen_is_opened_for_each_order_type(self):
        types = ["逆指値<br>注文", "OCO<br>注文", "逆指値<br>注文", "IFDOCO<br>注文", "通常<br>注文"]
        seen = []
        self.show_orders(types)
        reopen = Mock(side_effect=lambda: self.show_orders(types) or True)
        captured = sample.open_modify_screens(
            self.browser, reopen, lambda name: seen.append((name, self.browser.find_element("tag name", "body").text)), timeout=2)
        self.assertEqual(captured, ["modify_stop", "modify_oco", "modify_ifdoco", "modify_normal"])
        self.assertEqual([(name, text.split()[-1]) for name, text in seen],
                         [("modify_stop", "0"), ("modify_oco", "1"), ("modify_ifdoco", "3"), ("modify_normal", "4")])
        self.assertTrue(all("注文訂正" in text for _, text in seen))
        # the order inquiry is shown again at the end, not an input screen
        self.assertIn("注文中", self.browser.find_element("tag name", "body").text)

    def test_a_link_which_does_not_show_the_modification_input_stops_the_step(self):
        self.show_orders(["OCO<br>注文"], heading="別の画面")
        snapshot = Mock()
        with self.assertRaises(sample.InquiryError):
            sample.open_modify_screens(self.browser, Mock(return_value=True), snapshot, timeout=1)
        snapshot.assert_not_called()

    def test_without_orders_nothing_is_pressed(self):
        self.browser.get("data:text/html;charset=utf-8," + quote("<meta charset='utf-8'><a>訂正</a><p>none</p>"))
        reopen = Mock()
        self.assertEqual(sample.open_modify_screens(self.browser, reopen, Mock(), timeout=1), [])
        reopen.assert_not_called()


class ExecutionFlagTests(unittest.TestCase):
    def run_check(self, arguments, executions):
        self.output = []
        return sample.run(client(), sample.parse(arguments), report=self.output.append, snapshot=lambda name: None,
                          modify=lambda: [], confirmation=lambda: {}, executions=executions)

    def test_the_execution_screens_are_opened_only_on_request(self):
        executions = Mock(return_value=True)
        self.assertTrue(self.run_check([], executions))
        executions.assert_not_called()
        self.assertTrue(self.run_check(["--executions"], executions))
        executions.assert_called_once_with()

    def test_executions_are_read_and_only_counted_in_the_output(self):
        stock = client()
        found = [Mock(side="現物買", code="9999", price=1234.0), Mock(side="現物売", code="9999", price=1234.0)]
        stock.list_today_executions.return_value = found[:1]
        stock.list_executions.return_value = found
        self.output, snapshots = [], []
        self.assertTrue(sample.run(stock, sample.parse(["--executions"]), report=self.output.append, snapshot=snapshots.append,
                                   modify=lambda: [], confirmation=lambda: {}, executions=Mock(return_value=True)))
        start, end = stock.list_executions.call_args.args
        self.assertEqual(end - start, sample.datetime.timedelta(days=30))
        text = "\n".join(self.output)
        self.assertIn("取引履歴の読取（30日）: 成功 2件", text)
        self.assertIn("現物売: 1件", text)
        self.assertNotIn("9999", text)
        self.assertNotIn("1234", text)
        self.assertIn("executions_history_shown", snapshots)
        stock.list_executions.side_effect = sample.InquiryError("empty result")
        self.assertFalse(sample.run(stock, sample.parse(["--executions"]), report=self.output.append, snapshot=snapshots.append,
                                    modify=lambda: [], confirmation=lambda: {}, executions=Mock(return_value=True)))

    def test_a_screen_which_was_not_saved_fails_the_check(self):
        self.assertFalse(self.run_check(["--executions"], Mock(return_value=False)))
        self.assertFalse(self.run_check(["--executions"], Mock(side_effect=RuntimeError("private-page-content"))))
        self.assertNotIn("private", "\n".join(self.output))


class ExecutionScreenTests(unittest.TestCase):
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

    @staticmethod
    def link(text, screen):
        return f"<a onclick=\"document.body.innerHTML='<p>{screen}</p>'\">{text}</a>"

    @staticmethod
    def window_link(text, screen):
        return f"<a onclick=\"window.open('', '_blank').document.body.innerHTML='<p>{screen}</p>'\">{text}</a>"

    def pages(self, **overrides):
        hidden = "<div style='display:none'>" + self.link("取引履歴", "hidden") + self.link("当日約定一覧", "hidden") + "</div>"
        pages = {"orders": hidden + self.link("当日約定一覧", "today") + self.window_link("約定状況", "status") + self.link("取消", "cancel"),
                 "holdings": hidden + self.link("取引履歴", "history") + self.link("売却", "sell")}
        pages.update(overrides)
        return pages

    def open_screens(self, pages, reachable=("orders", "holdings")):
        self.output, self.saved = [], []

        def reopen(page):
            if page not in reachable:
                return False
            self.browser.get("data:text/html;charset=utf-8," + quote("<meta charset='utf-8'>" + pages[page]))
            return True

        def snapshot(name):
            self.saved.append((name, self.browser.find_element("tag name", "body").text))

        return sample.open_execution_screens(self.browser, reopen, self.output.append, snapshot, timeout=4)

    def test_each_execution_screen_is_saved_from_the_page_with_its_link(self):
        self.assertTrue(self.open_screens(self.pages()))
        self.assertEqual(self.saved, [("executions_today", "today"), ("executions_status", "status"), ("executions_history", "history")])
        # The window opened by a link is closed again, and the browser stays on the last screen.
        self.assertEqual(len(self.browser.window_handles), 1)
        self.assertEqual(self.browser.find_element("tag name", "body").text, "history")

    def test_a_dialog_over_the_page_is_saved_and_cleared_by_loading_the_page_again(self):
        dialog = ("<a onclick=\"const d = document.createElement('div'); d.setAttribute('role', 'dialog');"
                  " d.textContent = 'status dialog'; document.body.appendChild(d)\">約定状況</a>")
        self.assertTrue(self.open_screens(self.pages(orders=self.link("当日約定一覧", "today") + dialog)))
        self.assertEqual(self.saved[1][0], "executions_status")
        self.assertIn("status dialog", self.saved[1][1])
        self.assertEqual(self.saved[2], ("executions_history", "history"))

    def test_a_missing_or_repeated_link_is_not_pressed(self):
        pages = self.pages(orders=self.link("当日約定一覧", "first") + self.link("当日約定一覧", "second"))
        self.assertFalse(self.open_screens(pages))
        self.assertEqual(self.saved, [("executions_history", "history")])
        self.assertEqual(sum("失敗" in line for line in self.output), 2)

    def test_a_page_which_cannot_be_shown_is_reported(self):
        self.assertFalse(self.open_screens(self.pages(), reachable=("holdings",)))
        self.assertEqual([name for name, _ in self.saved], ["executions_history"])

    def test_a_link_which_shows_nothing_new_is_not_saved(self):
        self.assertFalse(self.open_screens(self.pages(holdings="<a>取引履歴</a>")))
        self.assertEqual([name for name, _ in self.saved], ["executions_today", "executions_status"])


if __name__ == "__main__":
    unittest.main()
