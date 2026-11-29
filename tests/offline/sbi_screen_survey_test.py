"""Offline checks for the anonymized screen survey. No SBI connection is made."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

from selenium import webdriver

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/finance_client/sbi/sbi_util"))
sys.path.insert(0, str(ROOT / "samples"))
from sbi_util.screen_survey import ScreenSurveyError, capture, sanitize_node, sanitize_text  # noqa: E402
import sbi_screen_survey  # noqa: E402

PRIVATE = ("山田", "太郎", "トヨタ", "日本取引所", "ソニー", "7203", "6758", "1234567", "987,654", "987654", "2468",
           "secret", "sessionvalue", "private", "キオクシア", "285A", "130A",
           "taro-yamada", "AbCdEf", "user_id")

PAGE = """
<h1>注文入力</h1>
<p class="holder">山田 太郎 様</p><p>口座番号 123-1234567</p><p>林様の口座</p>
<div>買付余力 987,654円</div>
<table><tr><th>銘柄</th><th>注文番号</th><th>約定単価</th></tr>
<tr><td><a href="https://site.sbisec.co.jp/order?JSESSIONID=sessionvalue" onclick="send('private')">トヨタ自動車 7203</a></td>
<td>2468</td><td>2,468.5</td></tr>
<tr><td>日本取引所グループ</td><td data-account="private-1234567">ソニーグループ 6758</td></tr></table>
<form name="order7203" action="/private">
<input type="hidden" name="token" value="secret-token">
<select name="holding_285A"><option value="285A">キオクシア 285A</option><option value="130A0">285A</option></select>
<input name="input_quantity" value="987654">
<input type="password" id="pwd3" value="secret-password">
<textarea>private memo</textarea>
<label for="oco">OCO1（指値）</label><input type="radio" id="oco" name="order_type" value="F" checked>
<label>逆指値</label><input type="radio" name="order_type" value="sp_deposit">
<input type="radio" name="owner" value="taro-yamada"><button value="secret-token">取消</button>
<select name="plan"><option value="AbCdEf">特定</option><option value="user_id">一般</option></select>
<select name="limit_day"><option value="20261215">12/15(火)</option></select>
<input type="submit" id="confirm" value="注文確認画面へ">
<img alt="取消" src="https://site.sbisec.co.jp/private.png">
<div style="display:none"><label>期間指定</label></div>
</form>
<iframe srcdoc="<label>執行条件</label><p>山田太郎</p>"></iframe>
<script>var privateValue = "secret-script";</script>
"""


class FixtureDriver:
    """Offers only what a read needs; clicks, typing and navigation are not available."""

    def __init__(self, browser, url="https://site.sbisec.co.jp/offline-fixture"):
        """Show the fixture page of the browser as if it came from the given URL."""
        self.browser, self.current_url = browser, url

    def execute_script(self, script, *args):
        return self.browser.execute_script(script, *args)


class TextTests(unittest.TestCase):
    def test_public_labels_are_kept_with_numbers_masked(self):
        for text, expected in (("注文入力", "注文入力"), ("逆指値", "逆指値"), ("OCO1（指値）", "OCO1(指値)"),
                               ("IFD2 参照価格", "IFD2 参照価格"), ("期間指定", "期間指定"), ("取引パスワード", "取引パスワード"),
                               ("注文確認画面へ", "注文確認画面へ"), ("売買単位：100株", "売買単位:#株"),
                               ("12/15(火)", "#/#(火)"), ("1,234円", "#円"), ("注文はありません", "注文はありません")):
            with self.subTest(text=text):
                self.assertEqual(sanitize_text(text), expected)

    def test_other_text_is_dropped(self):
        for text in ("山田太郎", "山田 太郎 様", "林様の口座", "佐藤花子の口座", "トヨタ自動車", "日本取引所グループ",
                     "売れるネット広告社", "ソニーグループ 6758", "ともや", "金", "abc123token",
                     "注文を受け付けた山田太郎の口座をご確認ください"):
            with self.subTest(text=text):
                self.assertEqual(sanitize_text(text), "[text]")


class AttributeTests(unittest.TestCase):
    @staticmethod
    def clean(**attributes):
        return sanitize_node({"tag": "input", "attributes": attributes})["attributes"]

    def test_long_field_names_survive_and_tokens_do_not(self):
        for name in ("oco2_gsn_input_trigger_price", "gyakusashine_sashine_ifdoco_u", "doneoco2_input_trigger_price"):
            with self.subTest(name=name):
                self.assertEqual(self.clean(name=name, id=name), {"name": name, "id": name})
        for token in ("a8F3kQ9zLm2XpR7tVbN4cD6eH1jS", "sess_a8F3kQ9zLm2XpR7tVbN4cD6eH1jS", "QUJDREVGR0hJSktMTU5PUDEyMzQ1Njc4OTA="):
            with self.subTest(token=token):
                self.assertNotIn("kQ9z", self.clean(id=token)["id"])
                self.assertIn("[token]", self.clean(id=token)["id"])

    def test_radio_codes_are_kept_only_for_order_form_fields(self):
        for name in ("in_sasinari_kbn", "oco2_gsn_sasinari_kbn", "selected_limit_in", "ifoco_selected_limit_in"):
            with self.subTest(name=name):
                self.assertEqual(self.clean(type="radio", name=name, value="this_week")["value"], "this_week")
        for attributes in ({"type": "radio", "name": "owner"}, {"type": "hidden", "name": "in_sasinari_kbn"},
                           {"type": "checkbox", "name": "selected_limit_in"}):
            with self.subTest(attributes=attributes):
                self.assertEqual(self.clean(value="taro_yamada", **attributes)["value"], "[value]")
        # Even in an order form field, only short words without long numbers are codes.
        for value in ("taro-yamada-0001", "a8F3kQ9zLm2XpR7tVbN4", "user 1"):
            with self.subTest(value=value):
                self.assertEqual(self.clean(type="radio", name="selected_limit_in", value=value)["value"], "[value]")


class CaptureTests(unittest.TestCase):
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

    def setUp(self):
        self.browser.get("data:text/html;charset=utf-8," + quote("<meta charset='utf-8'>" + PAGE))

    def test_structure_is_recorded_without_account_data_or_page_changes(self):
        before = self.browser.page_source
        screen = capture(FixtureDriver(self.browser))
        recorded = json.dumps(screen, ensure_ascii=False)
        for value in PRIVATE:
            with self.subTest(private=value):
                self.assertNotIn(value, recorded)
        for value in ("注文入力", "注文番号", "約定単価", "OCO1(指値)", "逆指値", "期間指定", "執行条件", "注文確認画面へ",
                      "input_quantity", "pwd3", "order_type", '"value": "F"', '"value": "sp_deposit"', '"value": "[value]"', '"checked": true',
                      '"hidden": true', "取消"):
            with self.subTest(public=value):
                self.assertIn(value, recorded)
        self.assertFalse(screen["truncated"])
        self.assertEqual(before, self.browser.page_source)

    def test_other_sites_are_not_read(self):
        for url in ("http://site.sbisec.co.jp/", "https://sbisec.co.jp.example.com/", "https://evilsbisec.co.jp/",
                    "data:text/html,x"):
            with self.subTest(url=url):
                driver = Mock(current_url=url)
                with self.assertRaises(ScreenSurveyError):
                    capture(driver)
                driver.execute_script.assert_not_called()

    def test_command_saves_only_valid_names(self):
        with tempfile.TemporaryDirectory() as directory:
            answers = iter(["../escape", "buy_oco", "q"])
            messages = []
            sbi_screen_survey.run(FixtureDriver(self.browser), Path(directory), ask=lambda _: next(answers),
                                  report=messages.append)
            saved = os.listdir(directory)
            self.assertEqual(len(saved), 1)
            self.assertTrue(saved[0].endswith("_buy_oco.json"))
            content = (Path(directory) / saved[0]).read_text(encoding="utf-8")
            self.assertNotIn("sbisec", content)
            self.assertNotIn("山田", content)


if __name__ == "__main__":
    unittest.main()
