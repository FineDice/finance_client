"""Offline checks of the order modification input, on mock pages shaped like the surveyed screens."""

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote
from uuid import uuid4

from selenium import webdriver

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src/finance_client/sbi/sbi_util"))
from sbi_util.inquiry import read_orders  # noqa: E402
from sbi_util.order_forms import OrderFormError, UnverifiedConfirmation  # noqa: E402
from sbi_util.order_modify import prepare_oco_modification, prepare_stop_modification  # noqa: E402
from sbi_util.rpa import STOCK  # noqa: E402
from sbi_util.selenium_recovery import ActionOutcomeUnknown  # noqa: E402

# Typed into the mock form; a new value on every run.
TYPED_ON_THE_FORM = uuid4().hex

# The inquiry, the modification input and the confirmation replace one another in the same document. Every press
# of a link and the entered values are recorded.
SCRIPT = r"""
window.pressed = []; window.placed = false; window.sent = null;
const cell = html => '<td>' + html + '</td>';
const line = (label, value) => '<tr><th><b>' + label + '</b></th>' + cell(value) + '</tr>';
const radio = (id, name, label, extra) => '<input type="radio" id="' + id + '" name="' + name + '" ' + (extra || '') + '>'
  + '<label for="' + id + '">' + label + '</label>';
const text = id => '<input type="text" id="' + id + '" name="' + id + '" value="1">';
function inquiry() {
  const rows = window.orders.map(o => '<tr><td>(-)<a><p>' + o.id + '</p></a></td><td>注文中</td><td>' + o.kind + '</td>'
    + '<td><a class="seeds-link">架空商事</a><br>1111 / 東証</td><td>0円</td>'
    + '<td><p><a onclick="window.pressed.push(\'cancel ' + o.id + '\')">取消</a></p>'
    + '<p><a onclick="openScreen(\'' + o.id + '\')">訂正</a></p></td></tr>'
    + '<tr><td>特定 / A<p class="seeds-sticker">' + o.side + '</p></td><td>26/11/30<br>26/11/30</td>'
    + '<td>' + o.shares + '株<br>(' + o.shares + '株)</td><td>指値</td><td>1,300円<br>1,200円</td></tr>'
    + (o.kind === '通常注文' ? '' : '<tr><td>現在値が900円' + (window.direction || '以下') + 'になった時点で' + (o.kind === 'OCO注文' ? '成行に訂正' : '成行で執行')
    + '</td></tr>')).join('');
  document.querySelector('main').innerHTML = '<div>注文件数:' + window.orders.length + '件</div>'
    + '<table class="seeds-complex-table"><tbody>' + rows + '</tbody></table>';
}
function openScreen(id) {
  window.pressed.push('modify ' + id);
  const order = window.orders.find(o => o.id === id);
  const stop = order.kind === '逆指値注文';
  const info = [['表示名は未確認', '<p>' + order.kind + '</p>'], ['取引', '<p>' + order.side + '</p>'], ['注文番号', '<p>' + id + '</p>'],
    ['市場', '東証'], ['注文株数', order.shares + ' 株'], ['未約定株数', order.shares + ' 株']];
  if (window.tamper) window.tamper(info);
  let inputs;
  if (stop) {
    inputs = radio('sashine', 'in_sasinari_kbn', '指値', 'disabled') + radio('nariyuki', 'in_sasinari_kbn', '成行', 'disabled')
      + radio('gsn_radio', 'in_sasinari_kbn', '逆指値', 'checked') + '現在値が' + text('input_trigger_price')
      + radio('gsn_sasine', 'gsn_sasinari_kbn', '指値') + text('gsn_input_price')
      + radio('gsn_nariyuki', 'gsn_sasinari_kbn', '成行', 'checked');
  } else {
    inputs = text('oco1_input_price') + '現在値が' + text('oco2_input_trigger_price')
      + radio('oco2_sasine', 'oco2_gsn_sasinari_kbn', '指値', 'checked') + text('oco2_gsn_input_price')
      + radio('oco2_nariyuki', 'oco2_gsn_sasinari_kbn', '成行');
  }
  document.querySelector('main').innerHTML = '<h2 style="display:none">お知らせの確認</h2><h2>注文訂正</h2>'
    + '<table id="' + (stop ? 'normal' : 'oco') + '"><tbody>' + info.map(([k, v]) => line(k, v)).join('')
    + '<tr><th>訂正価格</th><td>' + inputs + '</td></tr></tbody></table>'
    + '<p>取引パスワード:<input type="password" id="pwd3" name="trade_pwd"></p>'
    + '<a id="botton1" onclick="confirmScreen()"><img alt="注文確認画面へ">確認</a>'
    + '<a id="botton2" style="display:none" onclick="window.placed = true"><img alt="注文発注">発注</a>'
    + '<label for="shouryaku">注文確認画面を省略</label><input type="checkbox" id="shouryaku">';
  document.getElementById('shouryaku').onchange = e => {
    document.getElementById('botton2').style.display = e.target.checked ? '' : 'none';
  };
  if (window.prepared) window.prepared();
}
function confirmScreen() {
  window.pressed.push('confirm');
  if (document.getElementById('shouryaku').checked) window.placed = true;
  window.sent = {};
  for (const input of document.querySelectorAll('input')) {
    if (input.type === 'text') window.sent[input.id] = input.value;
    if (input.type === 'radio' && input.checked) window.sent[input.name] = input.id;
  }
  const order = window.orders.find(o => o.id === window.pressed[0].split(' ')[1]);
  const yen = value => Number(value).toLocaleString('en-US') + '円';
  const condition = (trigger, limit, market) => '現在値が' + yen(trigger) + '以下になった時点で' + (limit ? yen(limit) + 'で執行' : market);
  const sent = window.sent;
  const rows = [['表示名は未確認', '<p>' + order.kind + '</p>'], ['取引', '<p>' + order.side + '</p>'], ['注文番号', order.id],
    ['銘柄コード', '1111'], ['銘柄', '架空商事'], ['市場', '東証'], ['注文期間', '2026/12/01'], ['注文株数', order.shares + ' 株'],
    ['未約定株数', order.shares + ' 株'], ['預り区分', '特定預り']];
  const changes = order.kind === '逆指値注文'
    ? [['訂正執行条件', '--'], ['訂正価格', condition(sent.input_trigger_price,
        sent.gsn_sasinari_kbn === 'gsn_sasine' && sent.gsn_input_price, '成行で執行')]]
    : [['OCO1(指値)/ 訂正執行条件', '指値'], ['OCO1(指値)/ 訂正価格', yen(sent.oco1_input_price)],
       ['OCO2(逆指値)/ 訂正条件', condition(sent.oco2_input_trigger_price,
         sent.oco2_gsn_sasinari_kbn === 'oco2_sasine' && sent.oco2_gsn_input_price, '成行に訂正')], ['期間', '2026/12/01']];
  if (window.alter) window.alter(rows, changes);
  const table = (title, body) => '<table><thead><tr><th><b>' + title + '</b></th></tr></thead><tbody>'
    + body.map(([k, v]) => line(k, v)).join('') + '</tbody></table>';
  document.querySelector('main').innerHTML = '<h2>' + (window.heading || '注文訂正(確認)') + '</h2>'
    + '<table><tbody><tr><td>' + table('ご注文内容', rows) + table(window.title || '訂正注文内容', changes)
    + '</td></tr></tbody></table><a onclick="window.placed = true">注文発注</a>';
}
inquiry();
"""

ORDERS = ("[{id: '101', kind: '逆指値注文', side: '現物売', shares: 100}, {id: '202', kind: 'OCO注文', side: '現物売', shares: 1000},"
          " {id: '303', kind: '逆指値注文', side: '現物買', shares: 100}, {id: '404', kind: '通常注文', side: '現物売', shares: 100}]")


class OrderModifyTests(unittest.TestCase):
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

    def load(self, setup="", orders=ORDERS):
        self.browser.get("data:text/html;charset=utf-8," + quote("<meta charset='utf-8'><main></main>"))
        # The functions are declared globally because their onclick attributes call them.
        self.browser.execute_script(
            "const s = document.createElement('script'); s.textContent = arguments[0]; document.body.appendChild(s);",
            f"window.orders = {orders}; {setup}\n{SCRIPT}")

    def state(self):
        return self.browser.execute_script("return [window.pressed, window.placed, window.sent]")

    def stop(self, order_id="101", trigger=890, limit=None):
        return prepare_stop_modification(self.browser, TYPED_ON_THE_FORM, order_id, trigger, limit, timeout=2)

    def oco(self, order_id="202", profit=1310, trigger=890, limit=None):
        return prepare_oco_modification(self.browser, TYPED_ON_THE_FORM, order_id, profit, trigger, limit, timeout=2)

    def test_a_stop_change_is_entered_and_verified_on_the_confirmation_screen(self):
        for limit, method in ((None, "gsn_nariyuki"), (880.5, "gsn_sasine")):
            with self.subTest(limit=limit):
                self.load()
                result = self.stop(limit=limit)
                self.assertEqual((result.order_id, result.code, result.order_type, result.quantity),
                                 ("101", "1111", "逆指値注文", 100))
                self.assertEqual(set(result.changes), {"訂正執行条件", "訂正価格"})
                pressed, placed, sent = self.state()
                self.assertEqual((pressed, placed), (["modify 101", "confirm"], False))
                self.assertEqual((sent["input_trigger_price"], sent["gsn_sasinari_kbn"], sent["in_sasinari_kbn"]),
                                 ("890", method, "gsn_radio"))
                if limit is not None:
                    self.assertEqual(sent["gsn_input_price"], "880.5")

    def test_an_oco_change_is_entered_and_verified_on_the_confirmation_screen(self):
        for limit, method in ((None, "oco2_nariyuki"), (880, "oco2_sasine")):
            with self.subTest(limit=limit):
                self.load()
                result = self.oco(limit=limit)
                self.assertEqual((result.order_id, result.order_type, result.quantity), ("202", "OCO注文", 1000))
                self.assertEqual(result.changes["期間"], "2026/12/01")
                pressed, placed, sent = self.state()
                self.assertEqual((pressed, placed), (["modify 202", "confirm"], False))
                self.assertEqual((sent["oco1_input_price"], sent["oco2_input_trigger_price"], sent["oco2_gsn_sasinari_kbn"]),
                                 ("1310", "890", method))
                if limit is not None:
                    self.assertEqual(sent["oco2_gsn_input_price"], "880")

    def test_only_a_listed_sell_order_of_the_requested_type_is_opened(self):
        for name, action in (("not listed", lambda: self.stop("999")), ("another type", lambda: self.stop("202")),
                             ("buy order", lambda: self.stop("303")), ("normal order", lambda: self.oco("404")),
                             ("stop as oco", lambda: self.oco("101"))):
            with self.subTest(name):
                self.load()
                with self.assertRaises(OrderFormError) as raised:
                    action()
                self.assertNotIsInstance(raised.exception, UnverifiedConfirmation)
                self.assertEqual(self.state(), [[], False, None])

    def test_an_order_is_opened_only_if_it_is_read_as_triggering_at_or_below(self):
        # "付近" is not a known condition: the order is listed, but its direction is not read.
        for direction, read in (("以上", "以上"), ("付近", None)):
            for name, order_id, action in (("stop", "101", self.stop), ("oco", "202", self.oco)):
                with self.subTest(name, direction=direction):
                    self.load(setup=f"window.direction = '{direction}';")
                    listed = {order.order_id: order for order in read_orders(self.browser, 2)}
                    self.assertEqual(listed[order_id].trigger_direction, read)
                    with self.assertRaisesRegex(OrderFormError, "at or below"):
                        action()
                    self.assertEqual(self.state(), [[], False, None])

    def test_an_unreadable_order_list_opens_nothing(self):
        self.load(orders="[{id: '101', kind: 'IFDOCO注文', side: '現物売', shares: 100}]")
        with self.assertRaises(OrderFormError):
            self.stop()
        self.assertEqual(self.state(), [[], False, None])

    def test_a_screen_for_another_order_is_not_filled(self):
        changes = {"order type": "info[0][1] = '<p>OCO注文</p>'", "side": "info[1][1] = '<p>現物買</p>'",
                   "number": "info[2][1] = '<p>1010</p>'", "market": "info[3][1] = 'PTS'",
                   "open shares": "info[5][1] = '200 株'", "number missing": "info.splice(2, 1)",
                   "number twice": "info.push(['注文番号', '101'])"}
        for name, change in changes.items():
            with self.subTest(name):
                self.load(setup=f"window.tamper = info => {{ {change}; }};")
                with self.assertRaises(OrderFormError):
                    self.stop()
                self.assertEqual(self.state(), [["modify 101"], False, None])

    def test_a_form_which_differs_from_the_surveyed_one_stops(self):
        for name, setup in (("stop is not selected", "document.getElementById('gsn_radio').checked = false;"),
                            ("missing field", "document.getElementById('input_trigger_price').remove();"),
                            ("skip cannot be unticked", "const box = document.getElementById('shouryaku');"
                             "box.checked = true; box.onclick = e => e.preventDefault();"),
                            ("immediate button shown", "document.getElementById('botton2').style.display = '';"),
                            ("another link", "document.querySelector('#botton1 img').alt = '注文発注';")):
            with self.subTest(name):
                self.load(setup=f"window.prepared = () => {{ {setup} }};")
                with self.assertRaises(OrderFormError):
                    self.stop()
                self.assertEqual(self.state(), [["modify 101"], False, None])

    def test_a_preselected_confirmation_skip_is_unticked_before_continuing(self):
        self.load(setup="window.prepared = () => { document.getElementById('shouryaku').checked = true; };")
        self.oco()
        self.assertEqual(self.state()[1], False)

    def check_unverified(self, action, alterations):
        for name, setup in alterations.items():
            with self.subTest(name):
                self.load(setup=setup)
                with self.assertRaises(UnverifiedConfirmation):
                    action()
                pressed, placed, _ = self.state()
                self.assertEqual((pressed[1:], placed), (["confirm"], False))

    @staticmethod
    def altered(changes):
        return {name: f"window.alter = (rows, changes) => {{ {change}; }};" for name, change in changes.items()}

    def test_a_confirmation_which_shows_another_order_is_not_verified(self):
        self.check_unverified(self.stop, self.altered({
            "order type": "rows[0][1] = '<p>OCO注文</p>'", "side": "rows[1][1] = '現物買'", "number": "rows[2][1] = '1010'",
            "code": "rows[3][1] = '2222'", "market": "rows[5][1] = 'PTS'", "shares": "rows[7][1] = '200 株'",
            "open shares": "rows[8][1] = '200 株'", "row missing": "rows.splice(3, 1)", "row twice": "rows.push(['取引', '現物売'])"}))
        self.check_unverified(self.stop, {"table of changes missing": "window.title = '別の表';"})

    def test_a_confirmation_which_shows_another_stop_change_is_not_verified(self):
        condition = "changes[1][1] = '現在値が{}になった時点で{}'"
        self.check_unverified(self.stop, self.altered({
            "trigger": condition.format("891円以下", "成行で執行"), "upwards": condition.format("890円以上", "成行で執行"),
            "limit instead of market": condition.format("890円以下", "880円で執行"),
            "execution condition": condition.format("890円以下", "引成で執行"), "method": "changes[0][1] = '不成'",
            "extra item": "changes.push(['訂正株数', '200株'])", "item missing": "changes.splice(0, 1)"}))
        self.check_unverified(lambda: self.stop(limit=880), self.altered({
            "market instead of limit": condition.format("890円以下", "成行で執行"),
            "limit price": condition.format("890円以下", "881円で執行")}))

    def test_a_confirmation_which_shows_another_oco_change_is_not_verified(self):
        self.check_unverified(self.oco, self.altered({
            "method": "changes[0][1] = '不成'", "take profit": "changes[1][1] = '1,311円'",
            "trigger": "changes[2][1] = '現在値が891円以下になった時点で成行に訂正'",
            "limit instead of market": "changes[2][1] = '現在値が890円以下になった時点で880円に訂正'",
            "period": "changes[3][1] = '2026/12/02'", "period unreadable": "changes[3][1] = '--'",
            "extra item": "changes.push(['訂正株数', '200株'])", "item missing": "changes.splice(3, 1)"}))

    def test_a_receipt_instead_of_a_confirmation_is_reported_as_unknown(self):
        for heading in ("注文訂正受付", "注文訂正完了"):
            with self.subTest(heading=heading):
                self.load(setup=f"window.heading = '{heading}';")
                with self.assertRaises(ActionOutcomeUnknown):
                    self.stop()

    def test_staying_without_a_confirmation_heading_is_not_called_a_confirmation(self):
        self.load(setup="window.heading = '注文訂正';")
        with self.assertRaises(OrderFormError) as raised:
            self.stop()
        self.assertNotIsInstance(raised.exception, UnverifiedConfirmation)

    def test_invalid_requests_touch_nothing(self):
        for name, action in (("number as int", lambda: self.stop(101)), ("quote in id", lambda: self.stop("1'0")),
                             ("negative trigger", lambda: self.stop(trigger=-1)), ("two decimals", lambda: self.stop(limit=1.25)),
                             ("profit below stop", lambda: self.oco(profit=800))):
            with self.subTest(name):
                browser = Mock()
                original, self.browser = self.browser, browser
                try:
                    with self.assertRaises(OrderFormError):
                        action()
                finally:
                    self.browser = original
                self.assertEqual(browser.method_calls, [])

    def test_stock_never_submits_and_read_only_clients_cannot_change_orders(self):
        stock = object.__new__(STOCK)
        stock.driver, stock.read_only, stock.trading_pass = Mock(), False, TYPED_ON_THE_FORM
        stock.open_ordered_position_page = Mock()
        for method, arguments in ((stock.modify_stop_sell, ("101", 890)), (stock.modify_oco_sell, ("202", 1310, 890))):
            with self.subTest(method=method.__name__), self.assertRaises(NotImplementedError):
                method(*arguments, submit=True)
        stock.read_only = True
        with self.assertRaises(RuntimeError):
            stock.modify_stop_sell("101", 890)
        stock.open_ordered_position_page.assert_not_called()
        self.assertEqual(stock.driver.method_calls, [])


if __name__ == "__main__":
    unittest.main()
