"""Offline checks of the holding and order inquiry, on mock pages shaped like the surveyed screens."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

from selenium import webdriver

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src/finance_client/sbi/sbi_util"))
from sbi_util.inquiry import Holding, InquiryError, Order, read_holdings, read_orders  # noqa: E402
from sbi_util.rpa import STOCK  # noqa: E402


def holding_row(name, code, quantity, ordered, average, current):
    def cell(column, first, second):
        return (f"<div class='seeds-table-item {column}'><div class='seeds-wd-full'>"
                f"<div class='seeds-wd-fit'><div class='seeds-inline'>{first}</div><div class='seeds-inline'>x</div></div>"
                f"<div class='seeds-wd-fit'><div class='seeds-inline'>{second}</div><div class='seeds-inline'>x</div></div>"
                "</div></div>")

    return ("<li class='seeds-table-row'><div class='seeds-table-item col-brand'><div>"
            f"<a class='seeds-link'>{name}</a><div class='seeds-flex'><div>{code}</div></div></div></div>"
            + cell("col-hold", quantity, f"({ordered}") + cell("col-unit", average, current)
            + "<div class='seeds-table-item col-operation'><a>買付</a><a>売却</a></div></li>")


def holdings_page(*sections):
    html = ""
    for account, rows in sections:
        html += (f"<section><h4 class='seeds-headline-sm'>{account}</h4><ul class='seeds-table'>"
                 "<li class='seeds-table-header'><div>銘柄 (コード)</div><div>保有株数<br>(売却注文中)</div>"
                 "<div>取得単価<br>現在値</div></li>" + "".join(rows) + "</ul></section>")
    return html


def order_rows(number="123", status="注文中", kind="通常<br>注文", code="1111", side="現物売", quantity="200<span>株</span><br>(100<span>株)</span>",
               condition="指値", price="1,234.5<span>円</span><br>1,200<span>円</span>"):
    return (f"<tr><td>(-)<a><p>{number}</p></a></td><td>{status}</td><td>{kind}</td>"
            f"<td><a class='seeds-link'>架空商事</a><br>{code} / 東証</td><td>0<span>円</span></td>"
            "<td><p><a>取消</a></p><p><a>訂正</a></p></td></tr>"
            f"<tr><td>特定 / A<p class='seeds-sticker'>{side}</p><span></span></td><td>26/11/30<br>26/12/18</td>"
            f"<td>{quantity}</td><td>{condition}</td><td>{price}</td></tr>")


def orders_page(rows, count):
    return (f"<div>注文件数:{count}件</div><table class='seeds-complex-table'><thead>"
            "<tr><th>注文番号</th><th>注文状況</th><th>注文</th><th>銘柄</th><th></th><th>取引</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>")


class InquiryTests(unittest.TestCase):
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

    def load(self, html):
        self.browser.get("data:text/html;charset=utf-8," + quote("<meta charset='utf-8'><main>" + html + "</main>"))

    def read(self, reader):
        return reader(self.browser, timeout=1)

    def test_holdings_keep_total_and_sellable_quantity_per_account(self):
        self.load(holdings_page(("特定預り", [holding_row("架空商事", "1111", "300", "100", "1,234.5", "1,300"),
                                          holding_row("架空電機", "285A", "100", "0", "900", "850.5")]),
                                ("一般預り", [holding_row("架空商事", "1111", "100", "100", "1,000", "1,300")])))
        holdings = self.read(read_holdings)
        self.assertEqual(holdings, [
            Holding("1111", "架空商事", 300, 100, 1234.5, 1300.0, "特定預り"),
            Holding("285A", "架空電機", 100, 0, 900.0, 850.5, "特定預り"),
            Holding("1111", "架空商事", 100, 100, 1000.0, 1300.0, "一般預り"),
        ])
        self.assertEqual([h.sellable_quantity for h in holdings], [200, 100, 0])

    def test_holdings_are_empty_only_with_an_explicit_message(self):
        self.load("<p>保有株式はありません。</p>")
        self.assertEqual(self.read(read_holdings), [])
        for html in ("<p>読み込み中</p>", holdings_page(("特定預り", [])),
                     holdings_page(("特定預り", [holding_row("架空商事", "1111", "--", "0", "1", "1")])),
                     holdings_page(("特定預り", [holding_row("架空商事", "1111", "100", "200", "1", "1")]))):
            with self.subTest(html=html[:40]), self.assertRaises(InquiryError):
                self.load(html)
                self.read(read_holdings)

    def test_paged_holdings_are_not_returned_partially(self):
        self.load(holdings_page(("特定預り", [holding_row("架空商事", "1111", "100", "0", "1", "1")])) + "<a>次へ</a>")
        with self.assertRaises(InquiryError):
            self.read(read_holdings)

    def test_normal_orders_are_read_with_their_number_and_status(self):
        self.load(orders_page(order_rows() + order_rows(number="124", side="現物買", condition="成行", price="--<br>1,200",
                                                        quantity="100<span>株</span><br>(100<span>株)</span>"), 2))
        self.assertEqual(self.read(read_orders), [
            Order("123", "注文中", "通常注文", "1111", "架空商事", "現物売", "特定 / A", "26/11/30", "26/12/18", 200, 100, "指値", 1234.5),
            Order("124", "注文中", "通常注文", "1111", "架空商事", "現物買", "特定 / A", "26/11/30", "26/12/18", 100, 100, "成行", None),
        ])

    def test_orders_are_empty_only_with_an_explicit_message(self):
        self.load("<p>現在、お客さまの株式未約定注文はございません。</p>")
        self.assertEqual(self.read(read_orders), [])
        self.load("<p>読み込み中</p>")
        with self.assertRaises(InquiryError):
            self.read(read_orders)

    def test_rows_which_have_not_been_surveyed_stop_the_read(self):
        extra = "<tr><td>条件</td><td>現在値が 1,000円 以下</td></tr>"
        for name, html in (("condition row", orders_page(order_rows() + extra, 1)),
                           ("fewer rows than counted", orders_page(order_rows(), 2)),
                           ("no count", orders_page(order_rows(), 1).replace("注文件数:1件", "")),
                           ("margin trade", orders_page(order_rows(side="信用新規買"), 1)),
                           ("unknown price", orders_page(order_rows(price="未定<br>1"), 1)),
                           ("open above total", orders_page(order_rows(quantity="100<br>(200"), 1))):
            with self.subTest(name), self.assertRaises(InquiryError):
                self.load(html)
                self.read(read_orders)

    def test_an_order_table_without_rows_needs_the_empty_message(self):
        self.load(orders_page("", 0))
        with self.assertRaises(InquiryError):
            self.read(read_orders)
        self.load("<p>現在、お客さまの株式未約定注文はございません。</p>" + orders_page("", 0))
        self.assertEqual(self.read(read_orders), [])

    def test_the_empty_message_does_not_hide_a_counted_order(self):
        self.load("<p>注文はありません</p>" + orders_page("", 1))
        with self.assertRaises(InquiryError):
            self.read(read_orders)

    def test_numbers_with_unexpected_characters_are_rejected(self):
        for html in (orders_page(order_rows(quantity="100abc<br>(100"), 1),
                     orders_page(order_rows(quantity="200株<br>(100株)x"), 1),
                     orders_page(order_rows(quantity="200株<br>(100株)<br>5"), 1),
                     orders_page(order_rows(price="1,2x<br>1,200"), 1),
                     orders_page(order_rows(price="--?<br>1,200"), 1)):
            with self.subTest(html=html[-260:]), self.assertRaises(InquiryError):
                self.load(html)
                self.read(read_orders)
        for quantity, price in (("123abc", "1"), ("100", "1,2x"), ("100", "1円x")):
            with self.subTest(quantity=quantity, price=price), self.assertRaises(InquiryError):
                self.load(holdings_page(("特定預り", [holding_row("架空商事", "1111", quantity, "0", price, "1")])))
                self.read(read_holdings)

    def test_numbers_with_their_units_are_read(self):
        self.load(holdings_page(("特定預り", [holding_row("架空商事", "1111", "1,000株", "100株)", "1,234.5円", "1,300 円")])))
        self.assertEqual(self.read(read_holdings), [Holding("1111", "架空商事", 1000, 100, 1234.5, 1300.0, "特定預り")])

    @staticmethod
    def condition_row(text="現在値が900円以下になった時点で成行"):
        return f"<tr><td class='seeds-left seeds-border-right'>{text}</td></tr>"

    def test_stop_and_oco_orders_keep_their_condition_row(self):
        stop = order_rows(number="201", status="待機中", kind="逆指値<br>注文", side="現物買", condition="-",
                          price="-<br>1,200<span>円</span>", quantity="100<span>株</span><br>(100<span>株)</span>")
        oco = order_rows(number="202", kind="OCO<br>注文")
        self.load(orders_page(stop + self.condition_row() + oco + self.condition_row("逆指値 900円以下") + order_rows(), 3))
        orders = self.read(read_orders)
        self.assertEqual(orders[0], Order("201", "待機中", "逆指値注文", "1111", "架空商事", "現物買", "特定 / A", "26/11/30", "26/12/18",
                                          100, 100, "-", None, "現在値が900円以下になった時点で成行"))
        self.assertEqual([(o.order_id, o.order_type, o.price, o.condition_detail) for o in orders[1:]],
                         [("202", "OCO注文", 1234.5, "逆指値 900円以下"), ("123", "通常注文", 1234.5, None)])

    def test_the_trigger_of_an_oco_order_is_read_from_its_condition_row(self):
        oco = order_rows(kind="OCO<br>注文")
        for text, expected in (("現在値が900円以下になった時点で成行に訂正", (900.0, "以下", "成行")),
                               ("OCO：現在値が 1,234.5 円以上になった時点で成行に訂正", (1234.5, "以上", "成行")),
                               ("現在値が<span>900</span>円以下になった時点で<br>指値(890円)に訂正", (900.0, "以下", "指値(890円)"))):
            with self.subTest(text=text):
                self.load(orders_page(oco + self.condition_row(text), 1))
                order = self.read(read_orders)[0]
                self.assertEqual((order.trigger_price, order.trigger_direction, order.triggered_order), expected)

    def test_a_limit_price_after_the_trigger_is_also_a_number(self):
        oco = order_rows(kind="OCO<br>注文")
        for text, expected in (("OCO：現在値が900円以下になった時点で800円に訂正", (900.0, "以下", "800円", 800.0)),
                               ("現在値が1,300円以下になった時点で 1,200.5 円に訂正", (1300.0, "以下", "1,200.5円", 1200.5)),
                               ("OCO：現在値が900円以上になった時点で成行に訂正", (900.0, "以上", "成行", None)),
                               ("現在値が900円以下になった時点で8,00円に訂正", (900.0, "以下", "8,00円", None)),
                               ("現在値が900円以下になった時点で指値(800円)に訂正", (900.0, "以下", "指値(800円)", None))):
            with self.subTest(text=text):
                self.load(orders_page(oco + self.condition_row(text), 1))
                order = self.read(read_orders)[0]
                self.assertEqual((order.trigger_price, order.trigger_direction, order.triggered_order, order.triggered_price), expected)

    def test_an_unknown_condition_text_gives_no_trigger_values(self):
        oco = order_rows(kind="OCO<br>注文")
        for text in ("現在値が900円になった時点で成行に訂正", "現在値が9,00円以下になった時点で成行に訂正",
                     "前日終値が900円以下になった時点で成行に訂正", "現在値が900円以下になった時点で成行に訂正済み",
                     "現在値が900円以下になった時点で成行に訂正 現在値が950円以上になった時点で成行に訂正"):
            with self.subTest(text=text):
                self.load(orders_page(oco + self.condition_row(text), 1))
                order = self.read(read_orders)[0]
                self.assertEqual((order.trigger_price, order.trigger_direction, order.triggered_order), (None, None, None))
                self.assertTrue(order.condition_detail)

    def test_the_trigger_of_a_stop_order_is_read_from_its_condition_row(self):
        stop = order_rows(kind="逆指値<br>注文", side="現物買", condition="-", price="-<br>1,200")
        for text, expected in (("逆指値：現在値が900円以上になった時点で成行で執行", (900.0, "以上", "成行", None)),
                               ("逆指値：現在値が 1,234.5 円以下になった時点で<br>成行で執行", (1234.5, "以下", "成行", None)),
                               ("逆指値：現在値が900円以下になった時点で800円で執行", (900.0, "以下", "800円", 800.0)),
                               ("現在値が900円以下になった時点で成行に訂正", (None, None, None, None)),
                               ("現在値が900円以下になった時点で成行で執行済み", (None, None, None, None)),
                               ("現在値が9,00円以下になった時点で成行で執行", (None, None, None, None))):
            with self.subTest(text=text):
                self.load(orders_page(stop + self.condition_row(text), 1))
                order = self.read(read_orders)[0]
                self.assertEqual((order.trigger_price, order.trigger_direction, order.triggered_order, order.triggered_price), expected)

    def test_condition_rows_must_fit_the_order_type(self):
        stop = order_rows(kind="逆指値<br>注文", condition="-", price="-<br>1,200")
        oco = order_rows(kind="OCO<br>注文")
        for name, html, count in (("stop without its row", stop, 1), ("oco without its row", oco + order_rows(), 2),
                                  ("normal order with a row", order_rows() + self.condition_row(), 1),
                                  ("two rows", oco + self.condition_row() + self.condition_row(), 1),
                                  ("empty row", oco + self.condition_row(""), 1),
                                  ("not surveyed type", order_rows(kind="IFDOCO<br>注文") + self.condition_row(), 1),
                                  ("no price on a normal order", order_rows(condition="-", price="-<br>1,200"), 1),
                                  ("count differs", oco + self.condition_row(), 2)):
            with self.subTest(name), self.assertRaises(InquiryError):
                self.load(orders_page(html, count))
                self.read(read_orders)

    def test_stock_stops_if_the_inquiry_page_cannot_be_opened(self):
        stock = object.__new__(STOCK)
        stock.driver = Mock()
        stock.open_position_page = Mock(return_value=False)
        stock.open_ordered_position_page = Mock(return_value=False)
        for method in (stock.list_holdings, stock.list_orders):
            with self.subTest(method=method.__name__), self.assertRaises(InquiryError):
                method()


if __name__ == "__main__":
    unittest.main()
