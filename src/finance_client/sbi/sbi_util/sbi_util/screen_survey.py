"""Record the structure of an SBI screen without account data, for building order and inquiry operations."""

# This module only reads the page which is already shown: it never navigates, clicks or types.
# Text is kept only when it is made of the order vocabulary below. Every other text, all digits,
# entered values, links and event handlers are dropped.

import re
import unicodedata
from urllib.parse import urlsplit

from . import order_type

# Words of order forms and inquiry tables. Add a word here when a public label is redacted.
VOCABULARY = (
    "注文", "発注", "指値", "逆指値", "成行", "不成", "引成", "寄成", "引指", "寄指", "寄付", "大引", "執行条件", "条件", "参照価格",
    "価格", "単価", "株価", "現在値", "数量", "株数", "売買単位", "単位", "有効期間", "期間指定", "期間", "当日中", "今週中", "期限",
    "営業日", "口座", "特定預り", "一般預り", "預り区分", "特定", "一般", "預り", "区分", "優先市場", "市場", "東証", "PTS", "SOR",
    "OCO", "IFDOCO", "IFD", "取引パスワード", "パスワード", "取引", "確認画面", "確認", "省略", "画面", "取消", "訂正", "照会", "約定",
    "未約定", "一部", "失効", "執行中", "待機中", "完了", "受付", "状況", "状態", "番号", "履歴", "一覧", "詳細", "明細", "内容",
    "銘柄", "コード", "国内株式", "株式", "現物買", "現物売", "現物", "信用", "買付", "売却", "買い", "売り", "保有", "取得", "評価",
    "損益", "日付", "日時", "受渡日", "受渡", "合計", "全て", "次へ", "前へ", "ページ", "認証", "戻る", "入力", "変更", "表示",
    "検索", "選択", "指定", "方法", "種類", "通常", "ありません", "ございません", "未満", "以上", "以下", "上限", "下限", "手数料",
    "代金", "余力", "管理", "ポートフォリオ", "現在", "お客", "最長", "金額", "税額", "成立",
)
# Particles, endings and punctuation which don't identify anyone.
_FILLERS = re.compile(r"してください|ください|します|する|した|して|です|ます|ません|[のをはにでとがへもや・、。:：()（）\[\]【】<>＜＞/／\-－+＋~～%％#＃*＊,，.．!！?？&＆|｜→←↑↓▼▲■□●○>\s]")
_UNITS = re.compile(r"[月火水木金土日年時分円株件回]")
_SYMBOLS_ONLY = re.compile(r"(?:[\W_]|[月火水木金土日年時分円株件回])+")
_WORDS = sorted(VOCABULARY, key=len, reverse=True)
# These identify a person, whatever else the text says.
_HONORIFIC = re.compile(r"様|さん|殿|氏名|名義")
_MAX_TEXT = 60
_MAX_NODES = 15000

# The only ASCII form values which are recorded, besides numbers of up to two digits.
_FORM_CODES = frozenset(order_type.PendingOrderConditions + order_type.PERIODS
                        + [order_type.GNERAL_DEPOSIT, order_type.TOKUTEI_DEPOSIT, "on"])

# Radio buttons choosing the execution type or the period of an order; their short values are form codes.
_ORDER_CHOICE_FIELDS = re.compile(r"(?:sasinari_kbn|selected_limit_in)$")

_VALUE_TYPES = ("radio", "checkbox", "submit", "button", "reset", "image")
_STRUCTURE_ATTRIBUTES = ("id", "name", "class", "type", "for", "role")
_LABEL_ATTRIBUTES = ("alt", "title", "aria-label", "placeholder")

# Runs in the page. It copies the element tree and never changes it.
COLLECT_SCRIPT = r"""
const limit = arguments[0], attributes = arguments[1], valueTypes = arguments[2];
let count = 0, truncated = false;
function walk(element) {
  if (count >= limit) { truncated = true; return null; }
  count += 1;
  const tag = element.tagName.toLowerCase();
  const node = {tag: tag, attributes: {}, text: [], children: []};
  for (const name of attributes) {
    const value = element.getAttribute(name);
    if (value !== null) node.attributes[name] = value;
  }
  const type = (element.getAttribute('type') || (tag === 'button' ? 'submit' : '')).toLowerCase();
  if (tag === 'option' || tag === 'button' || (tag === 'input' && valueTypes.includes(type))) {
    const value = element.getAttribute('value');
    if (value !== null) node.attributes.value = value;
  }
  for (const flag of ['checked', 'selected', 'disabled']) {
    if (element[flag] === true) node[flag] = true;
  }
  if (element.checkVisibility && !element.checkVisibility({visibilityProperty: true}) && tag !== 'option') node.hidden = true;
  if (['script', 'style', 'noscript', 'textarea', 'svg', 'template'].includes(tag)) return node;
  if (tag === 'iframe' || tag === 'frame') {
    let body = null;
    try { body = element.contentDocument && element.contentDocument.documentElement; } catch (error) {}
    if (body) { const child = walk(body); if (child) node.children.push(child); }
    return node;
  }
  for (const child of element.childNodes) {
    if (child.nodeType === Node.TEXT_NODE) {
      const text = child.textContent.trim();
      if (text) node.text.push(text);
    } else if (child.nodeType === Node.ELEMENT_NODE) {
      const copied = walk(child);
      if (copied) node.children.push(copied);
    }
  }
  return node;
}
const root = walk(document.documentElement);
return {root: root, node_count: count, truncated: truncated};
"""


class ScreenSurveyError(RuntimeError):
    pass


def sanitize_text(text):
    """Return the text with digits masked if it is made of known words, otherwise a placeholder."""
    normalized = " ".join(unicodedata.normalize("NFKC", str(text)).split())
    if not normalized:
        return ""
    # Mask every number, except the one naming an order leg, e.g. "OCO1" and "IFD2".
    masked = re.sub(r"((?:OCO|IFD)[12])|\d(?:[\d,.]*\d)?", lambda m: m[1] or "#", normalized)
    if len(masked) > _MAX_TEXT or _HONORIFIC.search(masked):
        return "[text]"
    rest = re.sub(r"(OCO|IFD)[12]", r"\1", masked)
    known = False
    for word in _WORDS:
        if word in rest:
            known = True
            rest = rest.replace(word, " ")
    if known:
        # At most one unknown character may remain beside the known words.
        return masked if len(_UNITS.sub("", _FILLERS.sub("", rest))) <= 1 else "[text]"
    # Without a known word only symbols and masked numbers or dates remain readable.
    if _SYMBOLS_ONLY.fullmatch(masked) and ("#" in masked or not _UNITS.search(masked)):
        return masked
    return "[text]"


def _mask_codes(value):
    """Mask runs of three or more digits: stock codes ("7203", "285A"), dates and account numbers."""
    return re.sub(r"\d{3,}", "#", value)


def _sanitize_identifier(value):
    """Keep id/name/class values, which locate elements, without embedded numbers or tokens."""
    value = str(value)[:200]
    # Underscores separate the words of field names such as "oco2_gsn_input_trigger_price", so a token
    # is a long unbroken run with a digit, or a long run mixing upper case, lower case and digits.
    value = re.sub(r"[A-Za-z0-9+/=%]{20,}", lambda m: "[token]" if re.search(r"\d", m[0]) else m[0], value)
    value = re.sub(r"[A-Za-z0-9_\-]{24,}", lambda m: "[token]" if all(re.search(p, m[0]) for p in (r"\d", "[a-z]", "[A-Z]")) else m[0], value)
    value = _mask_codes(value)
    return value if value.isascii() else sanitize_text(value)


def _sanitize_value(value, attributes):
    """Keep only known public form codes and button labels; any other value may identify the account."""
    if value in _FORM_CODES or re.fullmatch(r"[0-9]{0,2}", value):
        return value
    is_order_choice = (str(attributes.get("type", "")).lower() == "radio"
                       and _ORDER_CHOICE_FIELDS.search(str(attributes.get("name", ""))))
    if is_order_choice and re.fullmatch(r"(?!.*[0-9]{3})[A-Za-z0-9_]{1,16}", value):
        return value
    if value.isascii():
        return "[value]"
    return sanitize_text(value)


def sanitize_node(node):
    attributes = {}
    for name, value in node.get("attributes", {}).items():
        if name in _STRUCTURE_ATTRIBUTES:
            attributes[name] = _sanitize_identifier(value)
        elif name in _LABEL_ATTRIBUTES:
            attributes[name] = sanitize_text(value)
        elif name == "value":
            attributes[name] = _sanitize_value(value, node["attributes"])
    result = {"tag": node["tag"]}
    if attributes:
        result["attributes"] = attributes
    text = [clean for clean in (sanitize_text(part) for part in node.get("text", [])) if clean]
    if text:
        result["text"] = text
    for flag in ("checked", "selected", "disabled", "hidden"):
        if node.get(flag):
            result[flag] = True
    children = [sanitize_node(child) for child in node.get("children", [])]
    if children:
        result["children"] = children
    return result


def _require_sbi(url):
    parts = urlsplit(str(url))
    host = parts.hostname or ""
    if parts.scheme != "https" or not (host == "sbisec.co.jp" or host.endswith(".sbisec.co.jp")):
        raise ScreenSurveyError("The shown page is not an SBI HTTPS page; nothing was recorded")


def capture(driver):
    """Return the sanitized structure of the page the driver is showing. The URL is not recorded."""
    _require_sbi(driver.current_url)
    raw = driver.execute_script(COLLECT_SCRIPT, _MAX_NODES, list(_STRUCTURE_ATTRIBUTES + _LABEL_ATTRIBUTES), list(_VALUE_TYPES))
    _require_sbi(driver.current_url)  # the page must not have moved elsewhere while it was read
    return {"node_count": raw["node_count"], "truncated": raw["truncated"], "root": sanitize_node(raw["root"])}
