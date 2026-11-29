"""Offline checks of the stop, OCO and IFDOCO dry runs, on mock pages shaped like the surveyed screens."""

import datetime
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote
from uuid import uuid4

from selenium import webdriver

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src/finance_client/sbi/sbi_util"))
from sbi_util import order_forms  # noqa: E402
from sbi_util.order_forms import OrderFormError, UnverifiedConfirmation, prepare_buy_ifdoco, prepare_oco_sell, prepare_stop_sell  # noqa: E402
from sbi_util.rpa import STOCK  # noqa: E402
from sbi_util.selenium_recovery import ActionOutcomeUnknown  # noqa: E402

EXPIRY = datetime.date(2026, 12, 18)
# Typed into the mock form; a new value on every run.
TYPED_ON_THE_FORM = uuid4().hex


def period(radio, select, checked_first=True):
    labels = "".join(f"<label>{text}<input type='radio' name='{radio}'{' checked' if checked_first and not i else ''}></label>"
                     for i, text in enumerate(("当日中", "今週中", "期間指定")))
    return labels + f"<select name='{select}'><option>26/12/01</option><option>26/12/18</option></select>"


def radios(name, *choices):
    return "".join(f"<input type='radio' id='{identifier}' name='{name}'{' checked' if not i else ''}>"
                   f"<label for='{identifier}'>{text}</label>" for i, (identifier, text) in enumerate(choices))


def text(identifier, name=None):
    return f"<input type='text' id='{identifier}' name='{name or identifier}'>"


ACCOUNT = "<span id='sell_hitokutei_trade_kbn'>特定預り</span>"
STOP_FORM = ("<table id='normal'><tbody><tr><td><select id='input_market_normal'><option>東証</option><option>PTS</option></select></td></tr>"
             "<tr><td>" + text("input_quantity") + "</td><td>売買単位:100</td></tr><tr><td>"
             + radios("in_sasinari_kbn", ("sashine", "指値"), ("nariyuki", "成行"), ("gyakusashine_gsn2", "逆指値"))
             + "現在値が" + text("input_trigger_price")
             + radios("gsn_sasinari_kbn", ("gyakusashine_sashine", "指値"), ("gyakusashine_nariyuki", "成行"))
             + text("gsn_input_price") + "</td></tr><tr><td>" + period("selected_limit_in", "limit_in") + ACCOUNT + "</td></tr></tbody></table>")
OCO_FORM = ("<table id='oco' style='display:none'><tbody><tr><td>" + text("oco_input_quantity", "input_quantity") + "</td><td>売買単位:100</td></tr>"
            "<tr><td>" + text("oco1_input_price") + "現在値が" + text("oco2_input_trigger_price")
            + radios("oco2_gsn_sasinari_kbn", ("sashine_oco", "指値"), ("nariyuki_oco", "成行")) + text("oco2_gsn_input_price")
            + "</td></tr><tr><td>" + period("oco_selected_limit_in", "oco_limit_in") + ACCOUNT + "</td></tr></tbody></table>")
IFDOCO_FORM = ("<table id='ifdoco' style='display:none'><tbody><tr><td>" + text("ifdoco_input_quantity", "input_quantity")
               + "</td><td>売買単位:100</td></tr><tr><td>"
               + radios("ifoco_in_sasinari_kbn", ("sashine_ifdoco_u", "指値"), ("nariyuki_ifdoco_u", "成行"))
               + text("ifoco_input_price") + period("ifoco_selected_limit_in", "ifoco_limit_in")
               + "<input type='radio' name='ifdoco_hitokutei_trade_kbn' value='0'>特定預り"
               "<input type='radio' name='ifdoco_hitokutei_trade_kbn' value='1' checked>一般預り</td></tr><tr><td>"
               + text("doneoco1_input_price") + "現在値が" + text("doneoco2_input_trigger_price")
               + radios("doneoco2_gsn_sasinari_kbn", ("sashine_ifdoco", "指値"), ("nariyuki_ifdoco", "成行"))
               + text("doneoco2_gsn_input_price") + period("doneoco_selected_limit_in", "doneoco_limit_in") + "</td></tr></tbody></table>")

# The confirmation is drawn from what was typed, as the real server does.
SCRIPT = r"""
const value = id => document.getElementById(id).value;
const checked = id => document.getElementById(id).checked;
const selected = name => [...document.getElementsByName(name)].find(r => r.checked);
function until(radio, select) {
  const text = selected(radio).parentElement.textContent.trim();
  return text === '期間指定' ? document.getElementsByName(select)[0].selectedOptions[0].text : '26/11/30';
}
for (const tab of document.getElementsByName('stocktype')) {
  tab.onclick = () => {
    for (const other of document.getElementsByName('stocktype')) other.className = '';
    tab.className = 'md-l-current';
    for (const table of document.querySelectorAll('table[id]')) table.style.display = 'none';
    document.getElementById(tab.id.replace('stocktype_', '')).style.display = '';
  };
}
document.getElementById('shouryaku').addEventListener('change', event => {
  document.getElementById('botton2').style.display = event.target.checked ? '' : 'none';
});
document.getElementById('botton2').onclick = () => { window.placed = true; };
document.getElementById('botton1').onclick = () => {
  window.confirmClicks = (window.confirmClicks || 0) + 1;
  if (checked('shouryaku')) window.placed = true;
  const kind = document.querySelector('a[name=stocktype].md-l-current').id.replace('stocktype_', '');
  const after = (market, price) => checked(market) ? '成行' : value(price) + '円';
  const rows = [['取引', window.side], ['銘柄コード', window.code]];
  const day = (radio, select) => selected(radio).parentElement.textContent.trim() === '当日中' ? '当日注文' : until(radio, select);
  if (kind === 'normal') {
    rows.push(['期間', day('selected_limit_in', 'limit_in')], ['株数', value('input_quantity') + ' 株'],
      ['条件', '現在値が' + value('input_trigger_price') + '円以下になった時点で' + after('gyakusashine_nariyuki', 'gsn_input_price') + 'で執行'],
      ['預り区分', '特定預り'], ['市場', '東証']);
    rows.unshift(['表示名は未確認', '逆指値注文']);
  } else if (kind === 'oco') {
    rows.push(['期間', day('oco_selected_limit_in', 'oco_limit_in')], ['株数', value('oco_input_quantity') + ' 株'],
      ['OCO1(指値)/<br>価格', value('oco1_input_price') + ' 円'],
      ['OCO2(逆指値)/<br>条件', '現在値が' + value('oco2_input_trigger_price') + '円以下になった時点で'
        + after('nariyuki_oco', 'oco2_gsn_input_price') + 'に訂正'], ['預り区分', '特定預り'],
      ['OCO1(指値)/<br>執行条件', '指値'], ['市場', '東証']);
    rows.unshift(['表示名は未確認', 'OCO注文']);
  } else {
    const market = checked('nariyuki_ifdoco_u');
    rows.length = 0;
    rows.push(['表示名は未確認', 'IFDOCO注文'], ['IFD1'], ['取引', window.side], ['銘柄コード', window.code], ['銘柄', '架空商事'],
      ['市場', '東証'], ['期間', day('ifoco_selected_limit_in', 'ifoco_limit_in')], ['株数', value('ifdoco_input_quantity') + ' 株'],
      ['執行条件', market ? '成行' : '指値'], ['価格', market ? '--' : value('ifoco_input_price') + ' 円'],
      ['預り区分', selected('ifdoco_hitokutei_trade_kbn').value === '0' ? '特定預り' : '一般預り'],
      ['IFD2'], ['取引', '現物売'], ['OCO1(指値)/<br>執行条件', '指値'], ['OCO1(指値)/<br>価格', value('doneoco1_input_price') + ' 円'],
      ['OCO2(逆指値)/<br>条件', '現在値が' + value('doneoco2_input_trigger_price') + '円以下になった時点で'
        + after('nariyuki_ifdoco', 'doneoco2_gsn_input_price') + 'に訂正'], ['期間', day('doneoco_selected_limit_in', 'doneoco_limit_in')]);
  }
  if (window.tamper) window.tamper(rows);
  const table = rows.map(([k, v]) => '<tr><th><b>' + k + '</b></th>' + (v === undefined ? '' : '<td>' + v + '</td>') + '</tr>').join('');
  document.querySelector('main').innerHTML = '<h2>' + (window.heading || '注文確認(' + window.side + ')') + '</h2>'
    + '<table><tbody><tr><td><table><thead><tr><th><b>ご注文内容</b></th></tr></thead><tbody>' + table
    + '</tbody></table></td></tr></tbody></table>'
    + '<a><img alt="注文入力画面へ戻る"></a><a onclick="window.placed = true"><img alt="注文発注">注文発注</a>';
};
"""


def page(side, tabs, forms, skip_checked=False):
    links = "".join(f"<a id='stocktype_{tab}' name='stocktype'{' class=md-l-current' if not i else ''}>{tab}</a> "
                    for i, tab in enumerate(tabs))
    return (f"<main><h2>注文入力({side})</h2>{links}{forms}"
            "<p>取引パスワード:<input type='password' id='pwd3' name='trade_pwd'></p>"
            "<a id='botton1'><img alt='注文確認画面へ'>確認</a><a id='botton2' style='display:none'><img alt='注文発注'>発注</a>"
            f"<label for='shouryaku'>注文確認画面を省略</label><input type='checkbox' id='shouryaku'{' checked' if skip_checked else ''}>"
            "</main>")


class OrderFormTests(unittest.TestCase):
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

    def load(self, side="現物売", forms=STOP_FORM + OCO_FORM, tabs=("normal", "oco"), code="1111", setup="", **kwargs):
        html = "<meta charset='utf-8'>" + page(side, tabs, forms, **kwargs)
        self.browser.get("data:text/html;charset=utf-8," + quote(html))
        self.browser.execute_script(f"window.side = '{side}'; window.code = '{code}';" + SCRIPT + setup)

    def load_buy(self, **kwargs):
        self.load(side="現物買", forms=STOP_FORM + IFDOCO_FORM, tabs=("normal", "ifdoco"), **kwargs)

    def oco(self, **kwargs):
        arguments = dict(code="1111", quantity=200, take_profit=1300, stop_trigger=900, expires_on=EXPIRY)
        arguments.update(kwargs)
        return prepare_oco_sell(self.browser, TYPED_ON_THE_FORM, timeout=2, **arguments)

    def state(self):
        return self.browser.execute_script("return [window.confirmClicks || 0, !!window.placed]")

    def test_oco_sell_stops_on_the_confirmation_screen(self):
        self.load()
        result = self.oco()
        self.assertEqual(self.state(), [1, False])
        self.assertEqual((result.code, result.side, result.order_type, result.quantity), ("1111", "現物売", "OCO", 200))
        self.assertEqual(result.rows["株数"], "200株")
        self.assertEqual(result.rows["OCO2(逆指値)/条件"], "現在値が900円以下になった時点で成行に訂正")
        self.assertEqual(result.rows["期間"], "26/12/18")

    def test_oco_sell_with_a_stop_limit_price_for_today(self):
        self.load()
        result = self.oco(stop_limit=890.5, expires_on=None)
        self.assertEqual(result.rows["OCO2(逆指値)/条件"], "現在値が900円以下になった時点で890.5円に訂正")
        self.assertEqual(self.state(), [1, False])

    def test_stop_sell_market_and_limit(self):
        for limit, after in ((None, "成行"), (890, "890円")):
            with self.subTest(limit=limit):
                self.load()
                result = prepare_stop_sell(self.browser, TYPED_ON_THE_FORM, "1111", 100, 900, limit_price=limit, expires_on=EXPIRY, timeout=2)
                self.assertEqual(result.rows["条件"], f"現在値が900円以下になった時点で{after}で執行")
                self.assertEqual(self.state(), [1, False])

    def ifdoco(self, **kwargs):
        arguments = dict(code="1111", quantity=100, take_profit=1300, stop_trigger=900, limit_price=1000, expires_on=EXPIRY)
        arguments.update(kwargs)
        return prepare_buy_ifdoco(self.browser, TYPED_ON_THE_FORM, timeout=2, **arguments)

    def test_buy_ifdoco_is_verified_item_by_item(self):
        for limit, expires, method, price, period in ((1000, EXPIRY, "指値", "1000円", "26/12/18"),
                                                      (None, None, "成行", "--", "当日注文")):
            with self.subTest(limit=limit):
                self.load_buy()
                result = self.ifdoco(limit_price=limit, expires_on=expires)
                self.assertEqual(result.order_type, "IFDOCO")
                self.assertEqual((result.rows["IFD1/執行条件"], result.rows["IFD1/価格"], result.rows["IFD2/期間"]),
                                 (method, price, period))
                self.assertEqual(result.rows["IFD2/OCO1(指値)/価格"], "1300円")
                self.assertEqual(self.state(), [1, False])

    def test_an_ifdoco_confirmation_which_differs_from_the_request_is_unverified(self):
        changes = {"order type": "rows[0][1] = 'OCO注文'", "buy side": "rows[2][1] = '現物売'", "code": "rows[3][1] = '2222'",
                   "market": "rows[5][1] = 'PTS'", "buy period": "rows[6][1] = '当日注文'", "shares": "rows[7][1] = '1000 株'",
                   "buy method": "rows[8][1] = '成行'", "buy price": "rows[9][1] = '1300 円'", "account": "rows[10][1] = '一般預り'",
                   "sell side": "rows[12][1] = '現物買'", "take profit condition": "rows[13][1] = '不成'",
                   "take profit price": "rows[14][1] = '1000 円'", "trigger": "rows[15][1] = rows[15][1].replace('900', '90')",
                   "direction": "rows[15][1] = rows[15][1].replace('以下', '以上')", "sell period": "rows[16][1] = '26/12/01'",
                   "no second section": "rows.splice(11, 1)", "another section": "rows.splice(11, 0, ['IFD3'])",
                   "missing buy price": "rows.splice(9, 1)"}
        for name, change in changes.items():
            with self.subTest(name):
                self.load_buy(setup=f"window.tamper = rows => {{ {change}; }};")
                with self.assertRaises(UnverifiedConfirmation):
                    self.ifdoco()
                self.assertEqual(self.state(), [1, False])

    def test_a_market_ifdoco_rejects_a_price_or_a_limit_condition(self):
        for change in ("rows[8][1] = '指値'", "rows[9][1] = '1000 円'", "rows[6][1] = '26/12/18'"):
            with self.subTest(change=change):
                self.load_buy(setup=f"window.tamper = rows => {{ {change}; }};")
                with self.assertRaises(UnverifiedConfirmation):
                    self.ifdoco(limit_price=None, expires_on=None)

    def test_a_preselected_confirmation_skip_is_unticked_before_continuing(self):
        self.load(skip_checked=True, setup="document.getElementById('botton2').style.display = '';")
        self.oco()
        self.assertEqual(self.state(), [1, False])

    def test_nothing_is_clicked_if_the_confirmation_skip_cannot_be_unticked(self):
        self.load(skip_checked=True, setup="document.getElementById('shouryaku').onclick = e => e.preventDefault();")
        with self.assertRaises(OrderFormError):
            self.oco()
        self.assertEqual(self.state(), [0, False])

    def test_nothing_is_clicked_if_the_immediate_order_button_is_shown(self):
        self.load(setup="document.getElementById('botton2').style.display = '';")
        with self.assertRaises(OrderFormError):
            self.oco()
        self.assertEqual(self.state(), [0, False])

    def test_invalid_requests_do_not_continue(self):
        for name, arguments in (("not a multiple of the unit", {"quantity": 150}), ("zero", {"quantity": 0}),
                                ("take profit below stop", {"take_profit": 800}), ("negative price", {"stop_trigger": -1}),
                                ("date not offered", {"expires_on": datetime.date(2027, 1, 5)}), ("bad code", {"code": "11"}),
                                ("fraction of a share", {"quantity": 100.5}), ("a flag as quantity", {"quantity": True}),
                                ("a time of day", {"expires_on": datetime.datetime(2026, 12, 18, 9, 0)}),
                                ("a text date", {"expires_on": "2026-12-18"})):
            with self.subTest(name):
                self.load()
                with self.assertRaises(OrderFormError):
                    self.oco(**arguments)
                self.assertEqual(self.state(), [0, False])

    def test_a_form_which_differs_from_the_surveyed_one_stops(self):
        for name, setup in (("other account", "document.querySelectorAll('#sell_hitokutei_trade_kbn').forEach(e => e.textContent = '一般預り');"),
                            ("value rewritten", "document.getElementById('shouryaku').addEventListener('change', () => {});"
                             "document.getElementById('pwd3').oninput = () => { document.getElementById('oco1_input_price').value = '1'; };"),
                            ("missing field", "document.getElementById('oco2_input_trigger_price').remove();"),
                            ("tab does nothing", "document.getElementById('stocktype_oco').onclick = null;")):
            with self.subTest(name):
                self.load(setup=setup)
                with self.assertRaises(OrderFormError):
                    self.oco()
                self.assertEqual(self.state(), [0, False])

    def test_the_wrong_side_page_is_not_filled(self):
        self.load_buy()
        with self.assertRaises(OrderFormError):
            prepare_stop_sell(self.browser, TYPED_ON_THE_FORM, "1111", 100, 900, timeout=2)
        self.assertEqual(self.state(), [0, False])

    def test_a_confirmation_which_differs_from_the_request_is_an_error(self):
        for name, change in (("code", "rows[2][1] = '2222'"), ("side", "rows[1][1] = '現物買'"),
                             ("shares", "rows[4][1] = '2000 株'"), ("take profit", "rows[5][1] = '13000 円'"),
                             ("trigger", "rows[6][1] = rows[6][1].replace('900', '90')"),
                             ("direction", "rows[6][1] = rows[6][1].replace('以下', '以上')"),
                             ("expiry", "rows[3][1] = '26/12/01'"), ("account", "rows[7][1] = '一般預り'"),
                             ("missing row", "rows.splice(6, 1)"), ("order type", "rows[0][1] = '通常注文'"),
                             ("no order type", "rows.splice(0, 1)"),
                             ("order type only in another row", "rows.splice(0, 1); rows.push(['備考', 'OCO注文'])"),
                             ("execution condition", "rows[8][1] = '不成'"), ("no execution condition", "rows.splice(8, 1)"),
                             ("conditional stop limit", "rows[6][1] = rows[6][1].replace('成行に', '引成に')"),
                             ("market", "rows[9][1] = 'PTS'"), ("no market", "rows.splice(9, 1)")):
            with self.subTest(name):
                self.load(setup=f"window.tamper = rows => {{ {change}; }};")
                with self.assertRaises(UnverifiedConfirmation):
                    self.oco()
                self.assertEqual(self.state(), [1, False])

    def stop(self, **kwargs):
        arguments = dict(code="1111", quantity=100, trigger_price=900, expires_on=EXPIRY)
        arguments.update(kwargs)
        return prepare_stop_sell(self.browser, TYPED_ON_THE_FORM, timeout=2, **arguments)

    def test_a_today_only_request_is_unverified_if_a_date_is_shown(self):
        for name, prepare in (("oco", self.oco), ("stop", self.stop)):
            with self.subTest(name):
                self.load(setup="window.tamper = rows => { rows[3][1] = '26/12/18'; };")
                with self.assertRaises(UnverifiedConfirmation):
                    prepare(expires_on=None)
                self.assertEqual(self.state(), [1, False])

    def test_a_stop_confirmation_which_differs_from_the_request_is_an_error(self):
        for name, change in (("order type", "rows[0][1] = 'OCO注文'"), ("expiry", "rows[3][1] = '26/12/01'"),
                             ("shares", "rows[4][1] = '1000 株'"), ("market", "rows[7][1] = 'PTS'"),
                             ("two conditions", "rows.push(['備考', rows[5][1]])")):
            with self.subTest(name):
                self.load(setup=f"window.tamper = rows => {{ {change}; }};")
                with self.assertRaises(UnverifiedConfirmation):
                    self.stop()
                self.assertEqual(self.state(), [1, False])

    def test_an_unrequested_execution_condition_after_the_stop_is_an_error(self):
        for condition in ("不成", "引指", "寄指"):
            with self.subTest(condition=condition):
                self.load(setup="window.tamper = rows => {"
                          f" rows[5][1] = rows[5][1].replace('890円', '890円({condition})'); }};")
                with self.assertRaises(OrderFormError):
                    prepare_stop_sell(self.browser, TYPED_ON_THE_FORM, "1111", 100, 900, limit_price=890, expires_on=EXPIRY,
                                      timeout=2)
                self.assertEqual(self.state(), [1, False])

    def test_a_receipt_instead_of_a_confirmation_is_reported_as_unknown(self):
        self.load(setup="window.heading = '注文受付(現物売)';")
        with self.assertRaises(ActionOutcomeUnknown):
            self.oco()

    def test_a_missing_confirmation_is_an_error(self):
        self.load(setup="document.getElementById('botton1').onclick = () => { window.confirmClicks = 1; };")
        with self.assertRaises(OrderFormError):
            self.oco()
        self.assertEqual(self.state(), [1, False])

    def test_real_orders_are_not_implemented_and_the_page_is_untouched(self):
        stock = object.__new__(STOCK)
        stock.driver, stock.read_only, stock.trading_pass = Mock(), False, TYPED_ON_THE_FORM
        for method, arguments in ((stock.place_stop_sell, ("1111", 100, 900)), (stock.place_oco_sell, ("1111", 100, 1300, 900)),
                                  (stock.place_buy_ifdoco, ("1111", 100, 1300, 900))):
            with self.subTest(method=method.__name__), self.assertRaises(NotImplementedError):
                method(*arguments, submit=True)
        self.assertEqual(stock.driver.method_calls, [])

    def test_the_check_command_only_requests_dry_runs_and_hides_values(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "samples"))
        import sbi_order_form_check as sample

        for order, method in (("stop", "place_stop_sell"), ("oco", "place_oco_sell"), ("ifdoco", "place_buy_ifdoco")):
            with self.subTest(order=order):
                stock = Mock()
                getattr(stock, method).return_value = Mock(rows={"銘柄コード": "9999"})
                arguments = [order, "--code", "1111", "--quantity", "100", "--stop", "900"]
                arguments += [] if order == "stop" else ["--take-profit", "1300"]
                output = []
                # The sample imports the package by its installed name; its error type is the one it catches.
                self.assertTrue(sample.prepare(stock, sample.parse(arguments), report=output.append))
                self.assertIs(getattr(stock, method).call_args.kwargs["submit"], False)
                self.assertEqual([name for name, _, _ in stock.method_calls], [method])
                self.assertNotIn("9999", "".join(output))
                getattr(stock, method).side_effect = RuntimeError("private-page-content")
                self.assertFalse(sample.prepare(stock, sample.parse(arguments), report=output.append))
                self.assertNotIn("private", "".join(output))

    def test_the_check_command_says_when_the_confirmation_is_shown_but_unverified(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "samples"))
        import sbi_order_form_check as sample

        stock = Mock()
        stock.place_buy_ifdoco.side_effect = sample.UnverifiedConfirmation("cannot be verified")
        arguments = ["ifdoco", "--code", "1111", "--quantity", "100", "--stop", "900", "--take-profit", "1300"]
        output = []
        self.assertFalse(sample.prepare(stock, sample.parse(arguments), report=output.append))
        message = " ".join(output)
        for part in ("確認画面まで進みました", "照合していません", "発注していません", "「注文発注」は押さないでください"):
            self.assertIn(part, message)
        self.assertNotIn("中止", message)

    def test_read_only_clients_cannot_prepare_orders(self):
        stock = object.__new__(STOCK)
        stock.driver, stock.read_only = Mock(), True
        with self.assertRaises(Exception) as caught:
            stock.place_oco_sell("1111", 100, 1300, 900)
        self.assertIn("read-only", str(caught.exception))
        self.assertEqual(stock.driver.method_calls, [])

    def test_the_sell_page_is_opened_from_the_matching_specific_account_row(self):
        row = ("<li class='seeds-table-row'><div class='seeds-table-item col-brand'><a>架空商事</a><div>{code}</div></div>"
               "<div class='col-hold'><div class='seeds-wd-fit'><div class='seeds-inline'>{held}</div></div>"
               "<div class='seeds-wd-fit'><div class='seeds-inline'>({ordered}</div></div></div>"
               "<div class='col-unit'><div class='seeds-wd-fit'><div class='seeds-inline'>1</div></div>"
               "<div class='seeds-wd-fit'><div class='seeds-inline'>1</div></div></div>"
               "<div class='col-operation'><a>買付</a><a onclick=\"window.sold='{code}-{account}'\">売却</a></div></li>")
        html = ""
        for account in ("一般預り", "特定預り"):
            html += (f"<h4 class='seeds-headline-sm'>{account}</h4><ul class='seeds-table'><li class='seeds-table-header'>"
                     "<div>保有株数<br>(売却注文中)</div><div>取得単価<br>現在値</div></li>"
                     + row.format(code="1111", held=300, ordered=100, account=account) + "</ul>")
        self.browser.get("data:text/html;charset=utf-8," + quote("<meta charset='utf-8'>" + html))
        order_forms.open_sell_page(self.browser, "1111", 200, timeout=2)
        self.assertEqual(self.browser.execute_script("return window.sold"), "1111-特定預り")
        self.browser.execute_script("window.sold = null")
        for code, quantity in (("2222", 100), ("1111", 300)):
            with self.subTest(code=code, quantity=quantity), self.assertRaises(OrderFormError):
                order_forms.open_sell_page(self.browser, code, quantity, timeout=2)
        self.assertIsNone(self.browser.execute_script("return window.sold"))


if __name__ == "__main__":
    unittest.main()
