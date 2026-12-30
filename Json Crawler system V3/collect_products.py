"""商品采集（V3 独立脚本，无 GUI）：对应 V2 阶段 02，逐域名采集 Shopify 商品 JSON 并清洗为九字段汇总。

用法:
    python collect_products.py

运行后在控制台依次输入两项:
    1) 项目路径（直接回车默认脚本同目录；读取 <路径>/Json 下的 <域名>.csv）
    2) 选项字典（直接回车使用默认；可只写要改的键）:
       {
         "skip_image_positions": [1, -1],   # 相册跳图位置，正数从头数(1 起)，负数从尾数(-1 起)
         "use_standard_sizes": false,        # 尺码值套用标准字母序列
         "keep_description_images": false,   # 保留描述图片
         "keep_description_tables": false,   # 保留描述表格
          "description_to_ul": false,         # 描述文本转成单个 <ul>
          "refresh_existing": false,          # 强制重新采集已有商品
         "browser_path": "",                 # 浏览器可执行文件，默认自动查找 Chrome/Edge
         "proxy": "http://127.0.0.1:7897"    # 浏览器代理，传 "" 关闭
       }

输出（<项目>/Json/Data Analysis/）:
    <域名>.json     商品汇总（九字段 + 可选 currency/size_mode/description_*_mode/md5），支持断点续采
    _stage02_failures.txt  有失败时生成，全部成功时自动删除
    <项目>/exchange_rates.json  当天汇率缓存（非 USD 商品换算用）

退出码: 0 成功；2 输入错误；3 有失败但已保存部分结果；1 失败且未保存。
"""
import ast
import codecs
import csv
import json
import math
import os
import random
import re
import ssl
import sys
import tempfile
import time
import unicodedata
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urlparse, urlunparse, urlsplit, urlunsplit

try:
    import certifi
except ImportError:
    certifi = None

PORT_RANGE = (9222, 9322)
BROWSER_START_RETRIES = 3
DEFAULT_PROXY = "http://127.0.0.1:7897"
DELAY = 0.5                 # 每个商品采集后的间隔（秒）
TRANSIENT_RETRY_DELAY = 10  # 非 200/空数据的重试间隔（秒）
FLUSH_EVERY = 10            # 每累计多少条商品落盘一次
FLUSH_INTERVAL = 15.0       # 距上次落盘超过多少秒则落盘
CSV_ENCODING = "utf-8-sig"

DEFAULT_OPTIONS = {
    "skip_image_positions": [],
    "use_standard_sizes": False,
    "keep_description_images": False,
    "keep_description_tables": False,
    "description_to_ul": False,
    "refresh_existing": False,
    "browser_path": "",
    "proxy": DEFAULT_PROXY,
}


def log(message=""):
    print(message, flush=True)


# =====================================================================
# URL 规范化
# =====================================================================

_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2043\u2212\u2e3a\u2e3b\ufe58\ufe63\uff0d"
_DASH_TABLE = str.maketrans({ch: "-" for ch in _DASHES})
_ENCODED_DASHES = re.compile(
    "|".join(re.escape(quote(ch, safe="")) for ch in _DASHES), re.IGNORECASE
)


def normalize_url_dashes(url):
    """去除首尾空白，把 Unicode 横杠及其百分号编码统一为 ASCII 连字符。"""
    return _ENCODED_DASHES.sub("-", str(url or "").strip().translate(_DASH_TABLE))


def normalize_request_url(url):
    """统一横杠并对路径/查询/锚点做 UTF-8 百分号编码，保留已有转义。"""
    value = normalize_url_dashes(url)
    if not value:
        return value
    parts = urlsplit(value)

    def encode(text, safe):
        text = re.sub(r"%(?![0-9a-fA-F]{2})", "%25", text)
        encoded = quote(text, safe=safe + "%", encoding="utf-8")
        return re.sub(r"%[0-9a-fA-F]{2}", lambda m: m.group(0).upper(), encoded)

    return urlunsplit((
        parts.scheme, parts.netloc,
        encode(parts.path, "/:@!$&'()*+,;="),
        encode(parts.query, "/?:@!$&'()*+,;="),
        encode(parts.fragment, "/?:@!$&'()*+,;="),
    ))


# =====================================================================
# 原子写
# =====================================================================

def replace_file(target, writer, suffix):
    """writer 写入目标同目录临时文件，成功后原子替换目标；失败不覆盖原文件。"""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.stem}_", suffix=suffix, dir=target.parent)
    os.close(fd)
    try:
        writer(temporary)
        for attempt in range(5):
            try:
                os.replace(temporary, target)
                return target
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.2 * (attempt + 1))
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass
    return target


# =====================================================================
# 标题/分类/价格/选项清洗
# =====================================================================

def clean_product_title(value):
    """保留各语言文字、数字和组合音标，删除表情与其他符号并整理空白。"""
    text = str(value or "")
    text = re.sub(r"[0-9#*]\ufe0f?\u20e3", "", text)
    kept = []
    for char in text:
        code = ord(char)
        if 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF:
            continue
        category = unicodedata.category(char)
        if char.isspace():
            kept.append(" ")
        elif category[0] in ("L", "N") or category in ("Mn", "Mc"):
            kept.append(char)
    return " ".join("".join(kept).split())


def clean_category_name(value):
    """将分类名中的 ASCII 连字符换为空格，并整理空白。"""
    return " ".join(str(value or "").replace("-", " ").split())


def _is_missing_price(value):
    if value is None or isinstance(value, str) and not value.strip():
        return True
    try:
        return Decimal(str(value)) == 0
    except (InvalidOperation, ValueError):
        return False


def fill_missing_prices(price, compare):
    """售价与划线价缺失时互补，双方均缺失返回两个空串。"""
    price_missing = _is_missing_price(price)
    compare_missing = _is_missing_price(compare)
    if price_missing and compare_missing:
        return "", ""
    if price_missing:
        return compare, compare
    if compare_missing:
        return price, price
    return price, compare


COLOR_NAME_PATTERN = re.compile(r"colou?rs?|颜色", re.IGNORECASE)
SIZE_NAME_PATTERN = re.compile(r"sizes?|尺寸", re.IGNORECASE)


def is_color_name(name):
    return COLOR_NAME_PATTERN.search(str(name or "")) is not None


def is_size_name(name):
    return SIZE_NAME_PATTERN.search(str(name or "")) is not None


def canonical_option_name(name):
    text = str(name or "").strip()
    if is_color_name(text):
        return "Color"
    if is_size_name(text):
        return "Size"
    return text


def _dimension(name):
    if is_color_name(name):
        return "Color"
    if is_size_name(name):
        return "Size"
    return None


def clean_option_value(value):
    return value.replace("\\", "").replace("&", "") if isinstance(value, str) else value


def _country_size_to_standard(value):
    """按国家尺码映射表将数字尺码转为标准字母尺码，无法识别时原样返回。"""
    if not isinstance(value, str):
        return value
    match = re.fullmatch(r"(US|UK|AUS|FR|ITY)\s*(\d+)(W)?", value.strip(), re.IGNORECASE)
    if not match:
        return value
    country, number, wide = match.groups()
    country, number = country.upper(), int(number)
    if wide:
        maps = {
            "US": {16: "1X", 18: "2X", 20: "2X", 22: "3X", 24: "3X", 26: "4X"},
            "UK": {20: "1X", 22: "2X", 24: "2X", 26: "3X", 28: "3X", 30: "4X"},
            "AUS": {20: "1X", 22: "2X", 24: "2X", 26: "3X", 28: "3X", 30: "4X"},
            "FR": {48: "1X", 50: "2X", 52: "2X", 54: "3X", 56: "3X", 58: "4X"},
            "ITY": {52: "1X", 54: "2X", 56: "2X", 58: "3X", 60: "3X", 62: "4X"},
        }
        return maps.get(country, {}).get(number, value)
    maps = {
        "US": {0: "XXS", 2: "XS", 4: "S", 6: "M", 8: "L", 10: "XL", 12: "2XL", 14: "3XL", 16: "4XL"},
        "UK": {4: "XXS", 6: "XS", 8: "S", 10: "M", 12: "L", 14: "XL", 16: "2XL", 18: "3XL", 20: "1X", 22: "2X", 24: "2X", 26: "3X", 28: "3X", 30: "4X"},
        "AUS": {4: "XXS", 6: "XS", 8: "S", 10: "M", 12: "L", 14: "XL", 16: "2XL", 18: "3XL", 20: "1X", 22: "2X", 24: "2X", 26: "3X", 28: "3X", 30: "4X"},
        "FR": {32: "XXS", 34: "XS", 36: "S", 38: "M", 40: "L", 42: "XL", 44: "2XL", 46: "3XL", 48: "1X", 50: "2X", 52: "2X", 54: "3X", 56: "3X", 58: "4X"},
        "ITY": {36: "XXS", 38: "XS", 40: "S", 42: "M", 44: "L", 46: "XL", 48: "2XL", 50: "3XL", 52: "1X", 54: "2X", 56: "2X", 58: "3X", 60: "3X", 62: "4X"},
    }
    return maps.get(country, {}).get(number, value)


def _clean_size_value(value):
    """规范化 One Size、字母尺码和国家尺码，移除描述性括号及数字区间后缀。"""
    if not isinstance(value, str):
        return value
    if re.search(r"(?<![A-Za-z])one[\s_-]*size(?![A-Za-z])", value, re.IGNORECASE):
        return "One Size"
    text = value.split("(", 1)[0].split("（", 1)[0].strip()
    letter_sizes = (
        {"S", "M", "L", "OS", "ONESIZE", "ONE SIZE", "FREE SIZE"}
        | {"X" * count + "S" for count in range(1, 6)}
        | {"X" * count + "L" for count in range(1, 6)}
        | {f"{count}XL" for count in range(2, 11)}
    )
    compact_range = re.fullmatch(r"([A-Za-z]+)\s*\d+\s*[-–—]\s*\d+", text)
    if compact_range and compact_range.group(1).upper() in letter_sizes:
        return compact_range.group(1)
    if "/" in text:
        prefix, suffix = text.split("/", 1)
        prefix = prefix.strip()
        suffix_parts = suffix.split("/", 1)[0].replace("–", "-").replace("—", "-").replace(" ", "").split("-")
        if (prefix.upper() in letter_sizes and len(suffix_parts) in (1, 2)
                and all(part.isdigit() for part in suffix_parts)):
            text = prefix
    return _country_size_to_standard(text)


def _clean_values(values, *, size=False):
    cleaned = []
    for value in values:
        value = clean_option_value(value)
        if size:
            value = _clean_size_value(value)
        if isinstance(value, str) and not value.strip():
            continue
        if value not in cleaned:
            cleaned.append(value)
    return cleaned


def clean_product_option_values(product):
    """返回清理颜色/尺码后的商品副本，保留输入不变。含 option_counts 时按分析记录处理，否则同步清理变体字段。"""
    result = dict(product)
    options = product.get("options")
    if not isinstance(options, list):
        return result
    analysis = "option_counts" in product
    cleaned_options, dimensions, variant_fields = [], {}, []
    for index, entry in enumerate(options, 1):
        if not isinstance(entry, dict):
            cleaned_options.append(entry)
            continue
        prepared = dict(entry)
        if analysis:
            for name, values in entry.items():
                dimension = _dimension(name)
                if dimension is None:
                    continue
                if isinstance(values, dict):
                    mapping = {}
                    for value, image in values.items():
                        value = clean_option_value(value)
                        if dimension == "Size":
                            value = _clean_size_value(value)
                        if isinstance(value, str) and not value.strip():
                            continue
                        if value not in mapping or not mapping[value]:
                            mapping[value] = image
                    prepared[name] = mapping
                elif isinstance(values, list):
                    prepared[name] = _clean_values(values, size=dimension == "Size")
                else:
                    continue
                dimensions[dimension] = len(prepared[name])
        elif _dimension(entry.get("name")) is not None:
            dimension = _dimension(entry.get("name"))
            if isinstance(entry.get("values"), list):
                prepared["values"] = _clean_values(entry["values"], size=dimension == "Size")
            variant_fields.append((f"option{entry.get('position') or index}", dimension))
        cleaned_options.append(prepared)
    result["options"] = cleaned_options
    if analysis and isinstance(product.get("option_counts"), dict):
        counts = dict(product["option_counts"])
        for name in counts:
            dimension = _dimension(name)
            if dimension in dimensions:
                # 明细为空但历史计数为正时，保留缺失标记，交由续采补全。
                if dimensions[dimension] or not counts[name]:
                    counts[name] = dimensions[dimension]
        result["option_counts"] = counts
    elif variant_fields and isinstance(product.get("variants"), list):
        variant_dimensions = dict(variant_fields)
        result["variants"] = [
            {key: (_clean_size_value(value) if variant_dimensions[key] == "Size"
                   else clean_option_value(value)) if key in variant_dimensions else value
             for key, value in variant.items()}
            if isinstance(variant, dict) else variant
            for variant in product["variants"]
        ]
    return result


# =====================================================================
# 描述 HTML 清洗（保留 V2 的四步规则）
# =====================================================================

EMOJI_PATTERN = re.compile(
    r"[0-9#*]\ufe0f?\u20e3"
    r"|["
    r"\u00a9\u00ae\u203c\u2049\u2122\u2139"
    r"\u2194-\u2199\u21a9-\u21aa\u231a-\u231b\u2328\u23cf"
    r"\u23e9-\u23f3\u23f8-\u23fa\u24c2\u25aa-\u25ab\u25b6\u25c0\u25fb-\u25fe"
    r"\u2600-\u2604\u260e\u2611\u2614-\u2615\u2618\u261d"
    r"\u2620\u2622-\u2623\u2626\u262a\u262e-\u262f\u2638-\u263a"
    r"\u2640\u2642\u2648-\u2653\u265f-\u2660\u2663\u2665-\u2666\u2668"
    r"\u267b\u267e-\u267f\u2692-\u2697\u2699\u269b-\u269c\u26a0-\u26a1\u26a7"
    r"\u26aa-\u26ab\u26b0-\u26b1\u26bd-\u26be\u26c4-\u26c5\u26c8\u26ce-\u26cf"
    r"\u26d1\u26d3-\u26d4\u26e9-\u26ea\u26f0-\u26f5\u26f7-\u26fa\u26fd"
    r"\u2702\u2705\u2708-\u270d\u270f\u2712\u2714\u2716\u271d\u2721\u2728"
    r"\u2733-\u2734\u2744\u2747\u274c\u274e\u2753-\u2755\u2757\u2763-\u2764"
    r"\u2795-\u2797\u27a1\u27b0\u27bf\u2934-\u2935\u2b05-\u2b07"
    r"\u2b1b-\u2b1c\u2b50\u2b55\u3030\u303d\u3297\u3299"
    r"\u200d\u20e3\ufe0e\ufe0f"
    r"\U00010000-\U0010ffff"
    r"]"
)

MADE_HEAD_PATTERN = re.compile(r"^[\W_]*made\s+in\b", re.IGNORECASE)
SKU_PATTERN = re.compile(r"(?<![a-z])sku(?![a-z])", re.IGNORECASE)
REMOVED_TEXT_PATTERNS = (MADE_HEAD_PATTERN, SKU_PATTERN)
MADE_SENTENCE_PATTERN = re.compile(
    r"(?:^|(?<=[.!?]))[ \t]*made\s+in\b[^.!?\n]*[.!?]?", re.IGNORECASE)

TABLE_REF_PATTERN = re.compile(
    r"\b(?:size\s+)?(?:table|chart)\s+(?:below|above)\b"
    r"|\bsee\s+(?:the\s+)?(?:size\s+)?(?:table|chart)\b"
    r"|\brefer\s+to\s+(?:the\s+)?(?:size\s+)?(?:table|chart)\b"
    r"|见下(?:表|图|方表格)|如下表",
    re.IGNORECASE,
)
_SZ_CORE = (
    r"(?:size|sizing)\s*(?:guide|chart|table)"
    r"|measurements?(?:\s*(?:guide|chart|table))?"
    r"|尺码(?:表|对照表|指南|说明)?"
    r"|尺寸(?:表|对照表)?"
)
_SZ_UNIT = r"(?:[（(][^）)]*[）)])"
_SZ_REF = r"(?:as\s+a\s+reference|for\s+reference|reference)"
_SZ_FIT = r"(?:(?:&|and)[ \t]*)?fit"
_SZ_SEP = r"[ \t]*"
_SIZE_HEADING_SUFFIX = (
    r"(?:" + _SZ_SEP + _SZ_UNIT + r")?"
    + r"(?:" + _SZ_SEP + _SZ_REF + r")?"
    + r"(?:" + _SZ_SEP + _SZ_FIT + r")?"
)
SIZE_HEADING_FULL_PATTERN = re.compile(
    r"^(?:" + _SZ_CORE + r")[ \t]*" + _SIZE_HEADING_SUFFIX + r"[:：.。]?[ \t]*$", re.IGNORECASE)
SIZE_HEADING_PREFIX_PATTERN = re.compile(
    r"^(?:" + _SZ_CORE + r")[ \t]*" + _SIZE_HEADING_SUFFIX + r"[ \t]*(?:[:：\-–—]|$)[ \t]*", re.IGNORECASE)


def _normalize_heading_text(text):
    if not text:
        return ""
    text = text.replace("&nbsp;", " ").replace("\u00a0", " ")
    text = text.replace("\u200b", "").replace("\u200c", "").replace("\u200d", "")
    return re.sub(r"\s+", " ", text).strip()


def _clean_heading_text(text):
    """整段是尺码表标题返回 None（删除），带标题前缀返回剥前缀后的正文，否则原样返回。"""
    normalized = _normalize_heading_text(text)
    if not normalized:
        return text
    if SIZE_HEADING_FULL_PATTERN.match(normalized):
        return None
    stripped = SIZE_HEADING_PREFIX_PATTERN.sub("", normalized, count=1)
    if stripped != normalized:
        return stripped
    return text


def _drop_table_refs(text):
    if not text:
        return text
    lowered = text.casefold()
    if not any(token in lowered for token in ("table", "chart", "下表", "见下")):
        return text
    sentences = re.findall(r"[^.!?\n]*(?:[.!?]+|$)", text)
    return "".join(sent for sent in sentences if not TABLE_REF_PATTERN.search(sent))


class _Node:
    __slots__ = ("tag", "attrs", "content", "void")

    def __init__(self, tag, attrs=None, *, void=False):
        self.tag = tag
        self.attrs = attrs or []
        self.content = []
        self.void = void

    def append_text(self, data):
        if not data:
            return
        if self.content and isinstance(self.content[-1], str):
            self.content[-1] += data
        else:
            self.content.append(data)

    def raw_text(self):
        return "".join(item if isinstance(item, str) else item.raw_text() for item in self.content)

    def text_content(self):
        return _normalize_heading_text(unescape(self.raw_text()))


class _TableRefCleaner(HTMLParser):
    """删掉指向已删表格的句子，以及内容只剩尺码表标题的元素；先建树后判定。"""

    block_tags = {"p", "div", "li", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6"}
    heading_scope_tags = block_tags | {"section", "article", "header", "footer", "figcaption", "figure"}
    _VOID = {"br", "hr", "wbr", "img", "source", "track", "embed", "param", "meta", "link", "base", "input"}

    def __init__(self, *, drop_refs=True, drop_headings=True):
        super().__init__(convert_charrefs=False)
        self.drop_refs = drop_refs
        self.drop_headings = drop_headings
        self.root = _Node("#root")
        self.stack = [self.root]

    @staticmethod
    def _render_attrs(attrs):
        return "".join(f' {name}="{escape(value, quote=True)}"'
                       for name, value in attrs if value is not None)

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, attrs, void=tag in self._VOID)
        self.stack[-1].content.append(node)
        if not node.void:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].content.append(_Node(tag, attrs, void=True))

    def handle_endtag(self, tag):
        for position in range(len(self.stack) - 1, 0, -1):
            if self.stack[position].tag == tag:
                del self.stack[position:]
                break

    def handle_data(self, data):
        if self.drop_refs:
            data = _drop_table_refs(data)
            if not data:
                return
        self.stack[-1].append_text(data)

    def handle_entityref(self, name):
        self.stack[-1].append_text(f"&{name};")

    def handle_charref(self, name):
        self.stack[-1].append_text(f"&#{name};")

    def _emit(self, node, out):
        if node.void:
            out.append(f"<{node.tag}>" if node.tag in ("br", "hr", "wbr")
                       else f"<{node.tag}{self._render_attrs(node.attrs)}>")
            return
        if node.tag == "#root":
            for item in node.content:
                if isinstance(item, str):
                    text = item
                    if text and self.drop_headings:
                        kept = []
                        for line in text.splitlines():
                            cleaned = _clean_heading_text(line)
                            if cleaned is not None:
                                kept.append(cleaned)
                        text = "\n".join(kept)
                    out.append(text)
                else:
                    self._emit(item, out)
            return
        if self.drop_headings and node.tag in self.heading_scope_tags:
            content = node.text_content()
            cleaned = _clean_heading_text(content)
            if cleaned is None:
                return
            if cleaned != content:
                node.content = [escape(cleaned, quote=False)]
        out.append(f"<{node.tag}{self._render_attrs(node.attrs)}>")
        for item in node.content:
            if isinstance(item, str):
                out.append(item)
            else:
                self._emit(item, out)
        out.append(f"</{node.tag}>")

    def get_html(self):
        out = []
        self._emit(self.root, out)
        return "".join(out).strip()


def strip_table_references(html, *, drop_refs=True, drop_headings=True):
    cleaner = _TableRefCleaner(drop_refs=drop_refs, drop_headings=drop_headings)
    cleaner.feed(html)
    cleaner.close()
    return cleaner.get_html()


def strip_made_sentences(text):
    """删除以 Made in 开头的句子并整理空白。"""
    if "made" not in text.casefold():
        return text
    cleaned = MADE_SENTENCE_PATTERN.sub("", text)
    if cleaned == text:
        return text
    if MADE_SENTENCE_PATTERN.match(text):
        cleaned = cleaned.lstrip(" \t")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned if cleaned.strip() else ""


class _Element:
    __slots__ = ("tag", "parts", "text", "direct_text", "closed", "has_payload")

    def __init__(self, tag):
        self.tag = tag
        self.parts = []
        self.text = []
        self.direct_text = []
        self.closed = False
        self.has_payload = False


class CleanBodyHtmlParser(HTMLParser):
    """第一步清洗：删标签与属性、删表情/产地/SKU 声明、规范空白，并可保留图片与表格。"""

    removed_content_tags = {"a", "video", "iframe", "object", "script", "style", "template", "noscript", "svg", "table"}
    removed_void_tags = {"img", "source", "track", "embed", "param", "meta", "link", "base", "input", "area", "col"}
    void_tags = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
    image_attrs = {"src"}
    table_structure_tags = {"table", "colgroup", "thead", "tbody", "tfoot", "tr"}
    unwrap_tags = {"div", "section", "article", "header", "footer", "main", "aside", "figure"}
    inline_unwrap_tags = {"span", "font", "b", "strong", "em", "i", "u", "s", "strike",
                          "small", "big", "sub", "sup", "abbr", "label", "mark"}
    br_list_tags = {"p", "div"}

    def __init__(self, *, keep_images=False, keep_tables=False):
        super().__init__(convert_charrefs=True)
        self.keep_images = bool(keep_images)
        self.keep_tables = bool(keep_tables)
        self.removed_content_tags = set(self.removed_content_tags)
        if self.keep_tables:
            self.removed_content_tags.discard("table")
        self.parts = []
        self.frames = []
        self.skip_stack = []
        self.removed_tables = 0
        self.removed_images = 0
        self.table_depth = 0

    @staticmethod
    def _render_attrs(attrs):
        return "".join(f' {name}="{escape(value, quote=True)}"'
                       for name, value in attrs if name in ("colspan", "rowspan", "span") and value is not None)

    def _current_parts(self):
        return self.frames[-1].parts if self.frames else self.parts

    def _current_text(self):
        return self.frames[-1].text if self.frames else None

    @staticmethod
    def _normalize_text_data(data):
        return re.sub(r"\s+", " ", data) if data else ""

    def _append_empty_frame(self, frame):
        self._current_parts().extend(frame.parts[:1])
        if frame.closed:
            self._current_parts().append(f"</{frame.tag}>")

    def _merge_into_parent(self, parts):
        self._current_parts().extend(parts)
        if self.frames:
            self.frames[-1].has_payload = True

    def _merge_frame(self, frame, parts):
        self._merge_into_parent(parts)
        text = self._current_text()
        if text is not None:
            text.extend(frame.text)

    def _absorb(self, frame):
        is_table_structure = frame.tag in self.table_structure_tags
        is_table_cell = self.table_depth > 0 and frame.tag in {"td", "th"}
        if is_table_structure:
            self._merge_frame(frame, frame.parts)
            return
        if self._should_drop(frame):
            if is_table_cell:
                self._append_empty_frame(frame)
            return
        inner = frame.parts[1:-1] if frame.closed else frame.parts[1:]
        if frame.tag in self.inline_unwrap_tags:
            self._merge_frame(frame, inner)
            return
        if not frame.has_payload:
            if is_table_cell:
                self._append_empty_frame(frame)
            return
        if frame.tag in self.unwrap_tags and not self._has_direct_text(frame):
            self._merge_frame(frame, inner)
            return
        if frame.tag in self.br_list_tags and any(part == "<br>" for part in inner):
            self._merge_frame(frame, self._br_to_list(inner))
            return
        self._merge_frame(frame, frame.parts)

    @staticmethod
    def _br_to_list(inner):
        segments = [[]]
        for part in inner:
            if part == "<br>":
                segments.append([])
            else:
                segments[-1].append(part)
        items = []
        for seg in segments:
            text = "".join(seg).strip()
            if text:
                items.append(f"<li>{text}</li>")
        return [f"<ul>{''.join(items)}</ul>"] if items else []

    @staticmethod
    def _has_direct_text(frame):
        return bool(frame.direct_text) and any(part.strip() for part in frame.direct_text)

    @staticmethod
    def _matches_text(text):
        if not text:
            return False
        text = re.sub(r"\s+", " ", text).strip()
        return bool(text) and any(pattern.search(text) for pattern in REMOVED_TEXT_PATTERNS)

    @classmethod
    def _should_drop(cls, frame):
        if not frame.text:
            return False
        text = re.sub(r"\s+", " ", " ".join(frame.text)).strip()
        if not text:
            return False
        if SKU_PATTERN.search(text):
            return True
        return bool(MADE_HEAD_PATTERN.search(text)) and not strip_made_sentences(text).strip()

    def handle_starttag(self, tag, attrs):
        if tag in self.removed_content_tags:
            if tag == "table":
                self.removed_tables += 1
            self.skip_stack.append(tag)
            return
        if tag == "img" and self.keep_images:
            if not self.skip_stack:
                attributes = "".join(f' {name}="{escape(value, quote=True)}"'
                                     for name, value in attrs if name in self.image_attrs and value is not None)
                self._current_parts().append(f"<img{attributes}>")
                if self.frames:
                    self.frames[-1].has_payload = True
            return
        if self.skip_stack:
            return
        if tag in self.removed_void_tags:
            if tag == "img":
                self.removed_images += 1
            return
        in_table = self.table_depth > 0
        if tag == "table":
            self.table_depth += 1
            in_table = True
        if in_table:
            if tag in self.void_tags:
                self._current_parts().append(f"<{tag}{self._render_attrs(attrs)}>")
                return
            frame = _Element(tag)
            frame.parts.append(f"<{tag}{self._render_attrs(attrs)}>")
            self.frames.append(frame)
            return
        if tag in self.void_tags:
            self._current_parts().append(f"<{tag}>")
            return
        frame = _Element(tag)
        frame.parts.append(f"<{tag}>")
        self.frames.append(frame)

    def handle_endtag(self, tag):
        if tag in self.removed_content_tags:
            for index in range(len(self.skip_stack) - 1, -1, -1):
                if self.skip_stack[index] == tag:
                    del self.skip_stack[index:]
                    break
            return
        if self.skip_stack or tag in self.void_tags:
            return
        if tag == "table" and self.table_depth > 0:
            self.table_depth -= 1
        index = next((i for i in range(len(self.frames) - 1, -1, -1) if self.frames[i].tag == tag), None)
        if index is None:
            self._current_parts().append(f"</{tag}>")
            return
        while len(self.frames) > index:
            frame = self.frames.pop()
            if frame.tag == tag:
                frame.parts.append(f"</{tag}>")
                frame.closed = True
            self._absorb(frame)

    def handle_startendtag(self, tag, attrs):
        if tag in self.removed_content_tags or self.skip_stack:
            return
        self.handle_starttag(tag, attrs)
        if tag not in self.void_tags:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.skip_stack:
            return
        data = EMOJI_PATTERN.sub("", data)
        if not data:
            return
        text = self._current_text()
        if text is not None:
            text.append(data)
        if self.frames:
            self.frames[-1].direct_text.append(data)
        data = strip_made_sentences(data)
        if not data:
            return
        if not self.frames:
            lines = data.splitlines()
            kept = [line for line in lines if not self._matches_text(line)]
            if len(kept) != len(lines):
                if not any(line.strip() for line in kept):
                    return
                data = "\n".join(kept)
            normalized = [self._normalize_text_data(line) for line in data.splitlines()]
            normalized = [line for line in normalized if line]
            if not normalized:
                return
            data = "\n".join(normalized)
        else:
            data = self._normalize_text_data(data)
            if not data:
                return
        self._current_parts().append(escape(data, quote=False))
        if data.strip() and self.frames:
            self.frames[-1].has_payload = True

    def get_html(self):
        while self.frames:
            self._absorb(self.frames.pop())
        return "".join(self.parts).strip()


STRUCTURE_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
STRUCTURE_AUTO_CLOSE_TAGS = frozenset({
    "p", "li", "dt", "dd", "td", "th", "tr", "thead", "tbody", "tfoot", "option",
})
STRUCTURE_SCOPES = {
    "li": {"ul", "ol"}, "dt": {"dl"}, "dd": {"dl"},
    "td": {"tr", "table"}, "th": {"tr", "table"},
    "tr": {"table", "thead", "tbody", "tfoot"},
    "thead": {"table"}, "tbody": {"table"}, "tfoot": {"table"},
    "p": {"table", "td", "th"}, "option": {"select", "datalist"},
}


def _render_start_tag(tag, attrs, self_closing=False):
    pieces = [f" {name}" if value is None else f' {name}="{escape(value, quote=True)}"'
              for name, value in attrs]
    text = f"<{tag}{''.join(pieces)}"
    return text + "/>" if self_closing else text + ">"


class _StructureRepair(HTMLParser):
    """显式栈修复 HTML：补全缺失结束标签、丢弃多余结束标签、纠正交叉嵌套。"""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.parts = []
        self.stack = []

    def _close_top(self):
        self.parts.append(f"</{self.stack.pop()}>")

    def _close_through(self, tag):
        if tag not in self.stack:
            return False
        while self.stack and self.stack[-1] != tag:
            self._close_top()
        if self.stack:
            self._close_top()
        return True

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in STRUCTURE_AUTO_CLOSE_TAGS:
            siblings = {"td", "th"} if tag in {"td", "th"} else ({"dt", "dd"} if tag in {"dt", "dd"} else {tag})
            for opened in reversed(self.stack):
                if opened in STRUCTURE_SCOPES.get(tag, set()):
                    break
                if opened in siblings:
                    self._close_through(opened)
                    break
        if tag in STRUCTURE_VOID_TAGS:
            self.parts.append(_render_start_tag(tag, attrs))
            return
        self.stack.append(tag)
        self.parts.append(_render_start_tag(tag, attrs))

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        self.parts.append(_render_start_tag(tag, attrs))
        if tag not in STRUCTURE_VOID_TAGS:
            self.parts.append(f"</{tag}>")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in STRUCTURE_VOID_TAGS or not self.stack:
            return
        if self.stack[-1] == tag:
            self._close_top()
            return
        if tag in self.stack:
            self._close_through(tag)

    def handle_data(self, data):
        self.parts.append(data)

    def handle_entityref(self, name):
        self.parts.append(f"&{name};")

    def handle_charref(self, name):
        self.parts.append(f"&#{name};")

    def handle_comment(self, data):
        self.parts.append(f"<!--{data}-->")

    def handle_decl(self, decl):
        self.parts.append(f"<!{decl}>")

    def result(self):
        while self.stack:
            self._close_top()
        return "".join(self.parts)


def repair_html_structure(html):
    """严格修复 HTML 结构，保证标签成对且嵌套合法；异常时原样返回。"""
    if not html:
        return ""
    text = str(html)
    repair = _StructureRepair()
    try:
        repair.feed(text)
        repair.close()
        return repair.result()
    except Exception:
        return text


_BR_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "dd", "div", "dl", "dt",
    "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5",
    "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
    "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
})
_BR_CONTENT_VOID_TAGS = frozenset({"img", "video", "iframe", "object", "embed", "hr"})


class _BrTokenParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tokens = []

    def handle_starttag(self, tag, attrs):
        self.tokens.append(("start", tag.lower(), self.get_starttag_text() or f"<{tag}>"))

    def handle_startendtag(self, tag, attrs):
        self.tokens.append(("start", tag.lower(), self.get_starttag_text() or f"<{tag}/>"))

    def handle_endtag(self, tag):
        self.tokens.append(("end", tag.lower(), f"</{tag}>"))

    def handle_data(self, data):
        self.tokens.append(("data", data, data))

    def handle_entityref(self, name):
        self.tokens.append(("data", f"&{name};", f"&{name};"))

    def handle_charref(self, name):
        self.tokens.append(("data", f"&#{name};", f"&#{name};"))

    def handle_comment(self, data):
        self.tokens.append(("other", "", f"<!--{data}-->"))

    def handle_decl(self, decl):
        self.tokens.append(("other", "", f"<!{decl}>"))


def _is_br_token(token):
    return token[0] == "start" and token[1] == "br"


def _br_side_has_content(tokens, index, step):
    j = index + step
    while 0 <= j < len(tokens):
        kind, name, raw = tokens[j]
        if kind == "data":
            if raw.strip():
                return True
        elif kind in ("start", "end"):
            if name in _BR_BLOCK_TAGS:
                return False
            if kind == "start" and name in _BR_CONTENT_VOID_TAGS:
                return True
        j += step
    return False


def strip_redundant_br(html):
    """删除段首/段尾、块级边界处及连续重复的 <br>（连续只留一个）。"""
    if not html:
        return ""
    text = str(html)
    if "<br" not in text.lower():
        return text
    parser = _BrTokenParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        return text
    tokens = []
    for token in parser.tokens:
        if _is_br_token(token):
            prev = len(tokens) - 1
            while prev >= 0 and tokens[prev][0] == "data" and not tokens[prev][2].strip():
                prev -= 1
            if prev >= 0 and _is_br_token(tokens[prev]):
                del tokens[prev + 1:]
                continue
        tokens.append(token)
    kept = []
    for i, token in enumerate(tokens):
        if _is_br_token(token) and not (_br_side_has_content(tokens, i, -1)
                                        and _br_side_has_content(tokens, i, 1)):
            continue
        kept.append(token[2])
    return "".join(kept)


def html_to_ul(source):
    """把 HTML 可见文本按块级边界提取为单个 <ul><li>；无文本返回空串。"""
    block_tags = frozenset({
        "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
        "section", "article", "header", "footer", "main", "aside", "figure",
        "figcaption", "dl", "dt", "dd", "details", "summary", "blockquote",
        "table", "tr", "td", "th", "thead", "tbody", "tfoot", "colgroup",
        "caption", "hr", "br", "address", "pre", "form", "fieldset",
        "legend", "nav", "center",
    })

    class _TextToUl(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.items, self._buf, self._skip = [], [], 0

        def _flush(self):
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            self._buf = []
            if text:
                self.items.append(escape(text, quote=False))

        def handle_starttag(self, tag, attrs):
            tag = tag.lower()
            if tag in ("script", "style"):
                self._skip += 1
            elif not self._skip and tag in block_tags:
                self._flush()

        def handle_startendtag(self, tag, attrs):
            self.handle_starttag(tag, attrs)

        def handle_endtag(self, tag):
            tag = tag.lower()
            if tag in ("script", "style"):
                self._skip = max(0, self._skip - 1)
            elif not self._skip and tag in block_tags:
                self._flush()

        def handle_data(self, data):
            if not self._skip:
                self._buf.append(data)

        def result(self):
            self._flush()
            if not self.items:
                return ""
            return "<ul>" + "".join(f"<li>{item}</li>" for item in self.items) + "</ul>"

    if not source:
        return ""
    parser = _TextToUl()
    try:
        parser.feed(str(source))
        parser.close()
    except Exception:
        pass
    return parser.result()


def clean_body_html(body_html, *, keep_images=False, keep_tables=False, to_ul=False):
    """描述四步清洗：结构清洗 → 表格引用清理 → 严格修复结构 → 删多余 <br>，可选转 <ul>。"""
    if not body_html:
        return ""
    html = str(body_html)
    parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
    parser.feed(html)
    parser.close()
    html = parser.get_html()
    refs_dirty = parser.removed_tables > 0 or parser.removed_images > 0
    drop_headings = not keep_tables
    if refs_dirty or drop_headings:
        without_refs = strip_table_references(html, drop_refs=refs_dirty, drop_headings=drop_headings)
        if without_refs != html:
            parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
            parser.feed(without_refs)
            parser.close()
            html = parser.get_html()
    cleaned = strip_redundant_br(repair_html_structure(html))
    if to_ul:
        converted = html_to_ul(cleaned)
        if converted:
            return converted
    return cleaned


# =====================================================================
# 商品数据模型（九字段 + 可选字段）
# =====================================================================

REQUIRED_FIELDS = ("url", "title", "fennei", "body_html", "price", "compare_at_price",
                   "images", "option_counts", "options")
CORE_REQUIRED_FIELDS = tuple(f for f in REQUIRED_FIELDS if f not in ("price", "compare_at_price"))
OPTIONAL_FIELDS = ("currency", "size_mode", "description_image_mode", "description_table_mode",
                   "description_ul_mode", "md5", "gallery_skip_positions")
ALLOWED_FIELDS = REQUIRED_FIELDS + OPTIONAL_FIELDS
SIZE_MODES = ("standard", "original")
DESCRIPTION_IMAGE_MODES = ("keep", "remove")
DESCRIPTION_TABLE_MODES = ("keep", "remove")
DESCRIPTION_UL_MODES = ("on", "off")


class ProductDataError(ValueError):
    """商品记录结构不合法。"""


def _as_text(value):
    return "" if value is None else str(value)


@dataclass
class OptionDimension:
    """选项维度：Color 是「颜色名→图片URL」映射，其余维度是取值列表。"""

    name: str
    values: object = field(default_factory=list)

    def __post_init__(self):
        self.name = str(self.name or "").strip()
        if isinstance(self.values, dict):
            self.values = {_as_text(k): _as_text(v) for k, v in self.values.items()}
        elif isinstance(self.values, str):
            self.values = [self.values]
        else:
            self.values = [_as_text(v) for v in (self.values or [])]

    @property
    def count(self):
        return len(self.values)

    def to_dict(self):
        return {self.name: dict(self.values) if isinstance(self.values, dict) else list(self.values)}


def dimensions_from_options(options):
    dims = []
    for entry in options or []:
        if isinstance(entry, dict):
            for name, values in entry.items():
                dims.append(OptionDimension(name=name, values=values))
    return dims


@dataclass
class Product:
    """一个商品的完整采集结果，构造时自动完成全部清洗与校验。"""

    url: str
    title: str
    fennei: str
    body_html: str
    price: str
    compare_at_price: str
    images: list = field(default_factory=list)
    options: list = field(default_factory=list)
    option_counts: dict = field(default_factory=dict)
    currency: str = ""
    size_mode: str = ""
    description_image_mode: str = "remove"
    description_table_mode: str = "remove"
    description_ul_mode: str = "off"
    md5: str = ""
    gallery_skip_positions: object = None

    def __post_init__(self):
        self.url = _as_text(self.url)
        self.title = clean_product_title(self.title)
        self.fennei = clean_category_name(self.fennei)
        self.body_html = _as_text(self.body_html)
        self.price = _as_text(self.price).strip()
        self.compare_at_price = _as_text(self.compare_at_price).strip()
        if not isinstance(self.images, list) or not all(isinstance(src, str) for src in self.images):
            raise ProductDataError("images 必须是图片地址字符串列表")
        if not isinstance(self.options, list):
            raise ProductDataError("options 必须是列表")
        self.images = list(self.images)
        raw_options = [entry.to_dict() if isinstance(entry, OptionDimension) else entry
                       for entry in (self.options or [])]
        for entry in raw_options:
            if not isinstance(entry, dict) or len(entry) != 1:
                raise ProductDataError("选项条目必须是单键字典")
        self.option_counts = self._normalize_counts(self.option_counts)
        self.currency = _as_text(self.currency).strip().upper()
        self.size_mode = _as_text(self.size_mode).strip()
        self.description_image_mode = _as_text(self.description_image_mode).strip() or "remove"
        self.description_table_mode = _as_text(self.description_table_mode).strip() or "remove"
        self.description_ul_mode = _as_text(self.description_ul_mode).strip() or "off"
        self.md5 = _as_text(self.md5).strip()

        cleaned = clean_product_option_values({"options": raw_options, "option_counts": self.option_counts})
        self.options = dimensions_from_options(cleaned.get("options") or [])
        self.option_counts = self._normalize_counts(cleaned.get("option_counts") or {})
        self.images = [src for src in self.images if src]
        self.body_html = clean_body_html(
            self.body_html,
            keep_images=self.description_image_mode == "keep",
            keep_tables=self.description_table_mode == "keep",
            to_ul=self.description_ul_mode == "on",
        )
        self.price, self.compare_at_price = fill_missing_prices(
            self.price, self.compare_at_price)
        for amount in (self.price, self.compare_at_price):
            if amount != "":
                try:
                    number = Decimal(str(amount))
                    valid = number.is_finite() and number >= 0
                except (InvalidOperation, ValueError):
                    valid = False
                if not valid:
                    raise ProductDataError(f"价格必须为非负有限数值：{amount!r}")
        self.url = normalize_request_url(self.url)

        parsed_url = urlsplit(self.url)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            raise ProductDataError("商品 url 必须是有效的 HTTP(S) 地址")
        if self.gallery_skip_positions is not None:
            self.gallery_skip_positions = validate_positions(self.gallery_skip_positions)
        if self.size_mode and self.size_mode not in SIZE_MODES:
            raise ProductDataError(f"未知尺码模式：{self.size_mode}")
        if self.description_image_mode not in DESCRIPTION_IMAGE_MODES:
            raise ProductDataError(f"未知描述图片模式：{self.description_image_mode}")
        if self.description_table_mode not in DESCRIPTION_TABLE_MODES:
            raise ProductDataError(f"未知描述表格模式：{self.description_table_mode}")
        if self.description_ul_mode not in DESCRIPTION_UL_MODES:
            raise ProductDataError(f"未知描述列表模式：{self.description_ul_mode}")
        if not self.option_counts:
            self.option_counts = {d.name: d.count for d in self.options}

    @staticmethod
    def _normalize_counts(counts):
        normalized = {}
        if not isinstance(counts, dict):
            return normalized
        for name, count in counts.items():
            try:
                normalized[str(name)] = int(count)
            except (TypeError, ValueError):
                continue
        return normalized

    def to_dict(self):
        """导出九字段及非默认可选字段；表格删除模式与描述列表关闭时省略。"""
        row = {
            "url": self.url, "title": self.title, "fennei": self.fennei,
            "body_html": self.body_html, "price": self.price,
            "compare_at_price": self.compare_at_price,
            "images": list(self.images), "option_counts": dict(self.option_counts),
            "options": [d.to_dict() for d in self.options],
        }
        if self.currency:
            row["currency"] = self.currency
        if self.size_mode:
            row["size_mode"] = self.size_mode
        row["description_image_mode"] = self.description_image_mode
        if self.description_table_mode != "remove":
            row["description_table_mode"] = self.description_table_mode
        if self.description_ul_mode != "off":
            row["description_ul_mode"] = self.description_ul_mode
        if self.md5:
            row["md5"] = self.md5
        if self.gallery_skip_positions is not None:
            row["gallery_skip_positions"] = list(self.gallery_skip_positions)
        return row

    @classmethod
    def from_dict(cls, data, strict=False, *, keep_images=None, keep_tables=None, description_ul=None):
        """从汇总记录创建商品；strict 校验核心字段/未知键/链接与模式，keep_* 可进一步限制保留策略。"""
        if not isinstance(data, dict):
            raise ProductDataError(f"商品记录必须是字典：{type(data).__name__}")
        if strict:
            missing = [name for name in CORE_REQUIRED_FIELDS if name not in data]
            if missing:
                raise ProductDataError(f"缺少必需字段：{', '.join(missing)}")
            unknown = [name for name in data if name not in ALLOWED_FIELDS]
            if unknown:
                raise ProductDataError(f"存在未知字段：{', '.join(unknown)}")
            if not isinstance(data.get("url"), str) or not data["url"]:
                raise ProductDataError("url 必须是非空字符串")
            if not isinstance(data.get("currency", ""), str):
                raise ProductDataError("currency 必须是字符串")
            if not isinstance(data.get("images"), list) or not all(isinstance(src, str) for src in data["images"]):
                raise ProductDataError("images 必须是图片地址字符串列表")
            if not isinstance(data.get("options"), list):
                raise ProductDataError("options 必须是列表")
            for entry in data["options"]:
                if not isinstance(entry, dict) or len(entry) != 1:
                    raise ProductDataError("选项条目必须是单键字典")
                name, values = next(iter(entry.items()))
                if (not isinstance(name, str) or not name.strip()
                        or not isinstance(values, (list, dict))):
                    raise ProductDataError("选项名称和明细类型不合法")
                if not all(isinstance(value, str) for value in values):
                    raise ProductDataError("选项取值必须是字符串")
                if isinstance(values, dict) and not all(isinstance(src, str) for src in values.values()):
                    raise ProductDataError("选项图片地址必须是字符串")
            counts = data.get("option_counts")
            if not isinstance(counts, dict) or any(
                    not isinstance(name, str) or not isinstance(count, int)
                    or isinstance(count, bool) or count < 0 for name, count in counts.items()):
                raise ProductDataError("option_counts 必须是非负整数计数字典")
            if data.get("size_mode", "standard") not in SIZE_MODES:
                raise ProductDataError(f"未知尺码模式：{data.get('size_mode')}")
            if data.get("description_image_mode", "remove") not in DESCRIPTION_IMAGE_MODES:
                raise ProductDataError(f"未知描述图片模式：{data.get('description_image_mode')}")
            if data.get("description_table_mode", "remove") not in DESCRIPTION_TABLE_MODES:
                raise ProductDataError(f"未知描述表格模式：{data.get('description_table_mode')}")
            if data.get("description_ul_mode", "off") not in DESCRIPTION_UL_MODES:
                raise ProductDataError(f"未知描述列表模式：{data.get('description_ul_mode')}")
        image_mode = _as_text(data.get("description_image_mode", "remove")).strip() or "remove"
        table_mode = _as_text(data.get("description_table_mode", "remove")).strip() or "remove"
        ul_mode = _as_text(data.get("description_ul_mode", "off")).strip() or "off"
        if keep_images is not None and not keep_images and image_mode == "keep":
            image_mode = "remove"
        if keep_tables is not None and not keep_tables and table_mode == "keep":
            table_mode = "remove"
        if description_ul and ul_mode != "on":
            ul_mode = "on"
        return cls(
            url=data.get("url", ""), title=data.get("title", ""), fennei=data.get("fennei", ""),
            body_html=data.get("body_html", ""), price=data.get("price", ""),
            compare_at_price=data.get("compare_at_price", ""), images=data.get("images") or [],
            options=data.get("options") or [],
            option_counts=data.get("option_counts") or {}, currency=data.get("currency", ""),
            size_mode=data.get("size_mode", ""), description_image_mode=image_mode,
            description_table_mode=table_mode, description_ul_mode=ul_mode, md5=data.get("md5", ""),
            gallery_skip_positions=data.get("gallery_skip_positions"),
        )


# =====================================================================
# 网络：Shopify JSON 监听、币种识别、汇率换算
# =====================================================================

_exchange_rates_cache = {}
_shop_currency_cache = {}


def to_shopify_json_url(url):
    """合规商品页地址补齐 .json 后缀，去掉尾部斜杠、查询参数和片段。"""
    parsed = urlparse(normalize_request_url(url))
    path = parsed.path.rstrip("/")
    if not path.endswith(".json"):
        path = f"{path}.json"
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


def group_targets_by_json_url(targets):
    """按商品 JSON 地址去重，返回 (分组字典, 重复条数)。每组保留首条的分类、md5 和去查询串的商品页地址。"""
    groups, duplicates = {}, 0
    for title, url, md5 in targets:
        original_url = normalize_request_url(url)
        if not original_url:
            continue
        json_url = to_shopify_json_url(original_url)
        if json_url in groups:
            duplicates += 1
            continue
        groups[json_url] = {
            "title": str(title or "").strip(),
            "md5": str(md5 or "").strip(),
            "original_url": urlunparse(urlparse(original_url)._replace(query="", fragment="")),
        }
    return groups, duplicates


def _declared_charset(response):
    try:
        headers = getattr(response, "headers", None) or {}
        content_type = str(headers.get("Content-Type") or headers.get("content-type") or "")
        charset = content_type.partition("charset=")[2].split(";", 1)[0].strip().strip("\"'")
        if charset:
            codecs.lookup(charset)
            return charset
    except (AttributeError, LookupError, TypeError, ValueError):
        pass
    return ""


def _parse_response_body(response):
    """直接解析监听到的原始响应体（UTF-8 → 响应头编码 → GB18030），避免浏览器渲染造成编码损坏。"""
    body = getattr(response, "body", None)
    if body is None:
        return None
    if isinstance(body, (dict, list)):
        return body
    raw = body if isinstance(body, (bytes, bytearray)) else str(body).encode("utf-8")
    candidates = ["utf-8-sig"]
    declared = _declared_charset(response)
    if declared and declared.lower() not in ("utf-8", "utf8", "utf-8-sig"):
        candidates.append(declared)
    candidates.append("gb18030")
    for encoding in candidates:
        try:
            return json.loads(bytes(raw).decode(encoding))
        except (UnicodeError, json.JSONDecodeError, ValueError):
            continue
    return None


def fetch_json(tab, json_url):
    """监听浏览器访问商品地址的响应，返回 (状态码, JSON数据)；导航后最多等待 30 秒。"""
    request_url = normalize_request_url(json_url)
    tab.listen.start(request_url)
    try:
        tab.get(request_url)
    except Exception as exc:
        log(f"  商品请求异常：{request_url}（{exc}）")
        raise
    packet = None
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        packet = tab.listen.wait(timeout=min(1.0, max(0.05, deadline - time.monotonic())))
        if packet:
            break
    status = packet.response.status if packet else 0
    if not packet:
        log(f"  未监听到商品 JSON 响应（status=0）：{request_url}")
    elif status != 200:
        log(f"  商品 JSON HTTP {status}：请求={request_url}；响应={getattr(packet, 'url', request_url)}")
    if status == 200:
        try:
            data = _parse_response_body(getattr(packet, "response", None))
        except Exception:
            data = None
        if data is not None:
            return status, data
        text = tab.run_js("return document.body.innerText") or tab.run_js("return document.body.textContent")
        try:
            return status, json.loads(text)
        except (json.JSONDecodeError, TypeError):
            pre_text = tab.run_js("return document.querySelector('pre')?.innerText || ''")
            if pre_text:
                try:
                    return status, json.loads(pre_text)
                except json.JSONDecodeError:
                    pass
            log(f"  商品 JSON HTTP 200，但响应内容无法解析：{request_url}")
            return status, None
    return status, None


def shop_origin(url):
    parsed = urlparse(normalize_url_dashes(url) or url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))


def extract_currency(data):
    """从商品/顶层/变体字段提取三字母币种代码（大写），找不到返回空串。"""
    if not isinstance(data, dict):
        return ""
    product = data.get("product", data)
    for key in ("currency", "presentment_currency"):
        value = str(product.get(key) or data.get(key) or "").strip().upper()
        if len(value) == 3 and value.isalpha():
            return value
    for variant in product.get("variants") or []:
        if not isinstance(variant, dict):
            continue
        for key in ("price_currency", "compare_at_price_currency", "currency"):
            value = str(variant.get(key) or "").strip().upper()
            if len(value) == 3 and value.isalpha():
                return value
    return ""


def detect_shop_currency_http(url):
    """请求店铺 /cart.js 识别币种，按站点根地址缓存；失败缓存并返回空串。"""
    origin = shop_origin(url)
    if not origin:
        return ""
    if origin in _shop_currency_cache:
        return _shop_currency_cache[origin]
    currency = ""
    try:
        req = urllib.request.Request(f"{origin}/cart.js", headers={"User-Agent": "Mozilla/5.0"})
        context = ssl.create_default_context()
        if certifi is not None:
            context.load_verify_locations(cafile=certifi.where())
        with urllib.request.urlopen(req, timeout=10, context=context) as response:
            currency = extract_currency(json.loads(response.read().decode()))
    except Exception as exc:
        log(f"  识别币种失败: {origin} ({exc})")
    _shop_currency_cache[origin] = currency
    log(f"  店铺币种: {currency} ({origin})" if currency else f"  未识别店铺币种，价格按原样保存 ({origin})")
    return currency


def _valid_exchange_rates(rates):
    if not isinstance(rates, dict):
        return {}
    valid = {}
    for currency, value in rates.items():
        code = str(currency).strip().upper()
        if isinstance(value, bool):
            continue
        try:
            rate = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if len(code) == 3 and code.isascii() and code.isalpha() and rate > 0 and math.isfinite(rate):
            valid[code] = rate
    return valid


def _read_exchange_rates_cache(path, today):
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("date") != today:
        return None
    if payload.get("status") != "ok" or payload.get("base") != "USD":
        return {}
    return _valid_exchange_rates(payload.get("rates"))


def _write_exchange_rates_cache(path, today, status, rates):
    payload = {"date": today, "base": "USD", "status": status, "rates": rates}
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    replace_file(path, lambda tmp: Path(tmp).write_text(text, encoding="utf-8"), ".tmp")


def _lock_exchange_rates(file):
    if os.name == "nt":
        import msvcrt
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(file.fileno(), fcntl.LOCK_EX)


def _request_exchange_rates():
    req = urllib.request.Request("https://open.er-api.com/v6/latest/USD",
                                 headers={"User-Agent": "Mozilla/5.0"})
    context = ssl.create_default_context()
    if certifi is not None:
        context.load_verify_locations(cafile=certifi.where())
    with urllib.request.urlopen(req, timeout=10, context=context) as response:
        data = json.loads(response.read().decode())
    if data.get("base_code", "USD") != "USD" or data.get("result", "success") != "success":
        raise ValueError("接口未返回美元基准汇率")
    rates = _valid_exchange_rates(data.get("rates"))
    if not rates:
        raise ValueError("接口未返回有效汇率")
    return rates


def fetch_exchange_rates(project_dir):
    """按项目目录和本地日期复用内存/磁盘中的 USD 汇率；当天失败不重试，返回空字典。"""
    path = Path(project_dir).absolute() / "exchange_rates.json"
    today = date.today().isoformat()
    cached = _exchange_rates_cache.get(path)
    if cached is not None and cached[0] == today:
        return cached[1]
    rates = {}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_name(".exchange_rates.lock").open("a+b") as lock:
            _lock_exchange_rates(lock)
            today = date.today().isoformat()
            stored = _read_exchange_rates_cache(path, today)
            if stored is not None:
                rates = stored
                log(f"[汇率] 复用 {today} 项目记录，{len(rates)} 种货币，{path}")
            else:
                _write_exchange_rates_cache(path, today, "pending", {})
                try:
                    rates = _request_exchange_rates()
                except Exception as exc:
                    log(f"[汇率] 获取失败，今天不再重试，保留原价和币种。{exc}")
                _write_exchange_rates_cache(path, today, "ok" if rates else "failed", rates)
                if rates:
                    log(f"[汇率] 已保存 {today} 汇率，{len(rates)} 种货币，{path}")
    except OSError as exc:
        log(f"[汇率] 项目缓存读写失败，{path}，{exc}")
    _exchange_rates_cache[path] = (today, rates)
    return rates


def convert_price_to_usd(price_str, currency, rates):
    if not price_str or not currency:
        return price_str
    currency = str(currency).upper().strip()
    if currency == "USD":
        return price_str
    rate = (rates or {}).get(currency)
    if not rate:
        return price_str
    try:
        amount = float(str(price_str).strip())
    except (ValueError, TypeError):
        return price_str
    return f"{amount / float(rate):.2f}"


def prices_to_usd(price, compare, currency, *, project_dir):
    """换算售价与划线价；汇率无效或金额非法时保留原价原币种。"""
    currency = str(currency or "").strip().upper()
    if not currency or currency == "USD":
        return price, compare, "USD" if currency == "USD" else currency
    rates = fetch_exchange_rates(project_dir)
    try:
        rate = float(rates.get(currency, 0))
        amounts = [float(value) for value in (price, compare) if value not in (None, "")]
        valid = (rate > 0 and math.isfinite(rate)
                 and all(amount >= 0 and math.isfinite(amount) for amount in amounts))
    except (TypeError, ValueError):
        valid = False
    if not valid:
        return price, compare, currency
    return (convert_price_to_usd(price, currency, rates),
            convert_price_to_usd(compare, currency, rates), "USD")


# =====================================================================
# 商品解析（Shopify product JSON → Product）
# =====================================================================

SIZE_VALUES_BY_COUNT = {
    1: ("One Size",), 2: ("S", "M"), 3: ("S", "M", "L"),
    4: ("S", "M", "L", "XL"), 5: ("S", "M", "L", "XL", "2XL"),
    6: ("XS", "S", "M", "L", "XL", "2XL"),
    7: ("XS", "S", "M", "L", "XL", "2XL", "3XL"),
    8: ("XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL"),
    9: ("XXS", "XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL"),
}


def standardize_size_values(size_values):
    original = list(size_values)
    return list(SIZE_VALUES_BY_COUNT.get(len(original), original))


def effective_size_mode(use_standard_sizes=True):
    return "standard" if use_standard_sizes else "original"


def has_missing_size_details(row):
    counts = row.get("option_counts") or {}
    if not isinstance(counts, dict) or not any(
        is_size_name(name) and isinstance(count, (int, float)) and count > 0
        for name, count in counts.items()
    ):
        return False
    return not any(
        is_size_name(name) and isinstance(values, list) and values
        for entry in row.get("options") or [] if isinstance(entry, dict)
        for name, values in entry.items()
    )


def needs_size_refresh(row, use_standard_sizes=True):
    if has_missing_size_details(row):
        return True
    counts = row.get("option_counts") or {}
    mode = effective_size_mode(use_standard_sizes)
    return (isinstance(counts, dict) and any(is_size_name(name) for name in counts)
            and row.get("size_mode", "standard") != mode)


def needs_option_refresh(row, use_standard_sizes=True):
    if needs_size_refresh(row, use_standard_sizes):
        return True
    counts = row.get("option_counts") or {}
    if not isinstance(counts, dict):
        return False
    detailed = {
        canonical_option_name(name).casefold()
        for entry in row.get("options") or [] if isinstance(entry, dict)
        for name, values in entry.items() if isinstance(values, (list, dict)) and values
    }
    return any(
        str(name).strip() and isinstance(count, (int, float)) and count > 0
        and canonical_option_name(name).casefold() not in detailed
        for name, count in counts.items()
    )


def needs_description_refresh(row, keep_images, keep_tables):
    return ((bool(keep_images) and row.get("description_image_mode", "remove") != "keep")
            or (bool(keep_tables) and row.get("description_table_mode", "remove") != "keep"))


def skip_image_indexes(count, positions):
    dropped = set()
    for position in positions or []:
        if position > 0:
            if 1 <= position <= count:
                dropped.add(position - 1)
        elif position < 0:
            index = count + position
            if 0 <= index < count:
                dropped.add(index)
    return dropped


def filter_gallery_images(images, skip_positions, color_urls):
    dropped = skip_image_indexes(len(images), skip_positions)
    kept = [src for index, src in enumerate(images) if index not in dropped]
    used = {url for url in (color_urls or []) if url}
    return [src for src in kept if src not in used]


def parse_product_object(data, *, url, title, fennei, options, md5="", project_dir=None):
    """把 Shopify product JSON 解析为 Product：众数价格互补、币种/汇率换算、颜色图映射、相册过滤、描述清洗。"""
    skip_positions = options["skip_image_positions"]
    use_standard_sizes = options["use_standard_sizes"]
    product = clean_product_option_values(data["product"])
    variants = product.get("variants") or []
    images = product.get("images") or []
    raw_options = product.get("options") or []
    size_mode = effective_size_mode(use_standard_sizes)

    def mode(field_name):
        counts = Counter("" if v.get(field_name) is None else v[field_name] for v in variants)
        return counts.most_common(1)[0][0] if counts else ""

    price, compare = fill_missing_prices(mode("price"), mode("compare_at_price"))
    currency = extract_currency(data) or ""
    if not currency:
        currency = detect_shop_currency_http(url)
    price, compare, currency = prices_to_usd(price, compare, currency, project_dir=project_dir)
    images = sorted(images, key=lambda image: image.get("position") or 0)
    images_by_id = {image["id"]: normalize_url_dashes(image["src"]) for image in images
                    if image.get("id") is not None and image.get("src")}
    by_name = {canonical_option_name(option["name"]): option.get("values") or []
               for option in raw_options}
    dimensions, color_urls = [], []
    color_option = next((option for option in raw_options if is_color_name(option.get("name"))), None)
    if color_option is not None:
        color_index = next((i for i, option in enumerate(raw_options, 1) if option is color_option), 1)
        color_field = f"option{color_option.get('position') or color_index}"
        colors = {}
        for color in color_option.get("values") or []:
            colors[color] = next(
                (images_by_id[v["image_id"]] for v in variants
                 if v.get(color_field) == color and v.get("image_id") in images_by_id), "")
        color_urls = list(colors.values())
        dimensions.append({"Color": colors})
    if "Size" in by_name:
        size_values = by_name["Size"]
        values = standardize_size_values(size_values) if size_mode == "standard" else size_values
        dimensions.append({"Size": list(values)})
    dimensions.extend({name: list(values)} for name, values in by_name.items()
                      if name and name not in ("Color", "Size") and values)
    gallery = [normalize_url_dashes(image["src"]) for image in images if image.get("src")]
    return Product(
        url=url, title=title, fennei=fennei, body_html=product.get("body_html"),
        price=price, compare_at_price=compare,
        images=filter_gallery_images(gallery, skip_positions, color_urls),
        options=dimensions,
        option_counts={name: len(values) for name, values in by_name.items()},
        currency=currency,
        size_mode=size_mode if "Size" in by_name else "",
        description_image_mode="keep" if options["keep_description_images"] else "remove",
        description_table_mode="keep" if options["keep_description_tables"] else "remove",
        description_ul_mode="on" if options["description_to_ul"] else "off",
        md5=md5,
        gallery_skip_positions=list(skip_positions),
    )


# =====================================================================
# 输入读取、浏览器、采集流程
# =====================================================================

def read_targets_from_csv(filepath):
    """读取 title,url,md5 三元组（首个非空行可为表头），跳过缺列或空链接行。"""
    targets = []
    with open(filepath, "r", encoding=CSV_ENCODING, newline="") as f:
        first_row = True
        for row in csv.reader(f):
            if not row or not any(str(cell).strip() for cell in row):
                continue
            if first_row:
                first_row = False
                if len(row) >= 2 and row[0].strip().lower() == "title" and row[1].strip().lower() == "url":
                    continue
            if len(row) < 2:
                continue
            url = normalize_request_url(row[1])
            if url:
                targets.append((str(row[0]).strip(), url, str(row[2]).strip() if len(row) >= 3 else ""))
    return targets


def collect_input_files(json_dir):
    """返回 Json 首层按名称排序的域名 CSV，排除索引和恢复副本。"""
    if not os.path.isdir(json_dir):
        return []
    files = []
    for name in sorted(os.listdir(json_dir)):
        path = os.path.join(json_dir, name)
        if not os.path.isfile(path) or not name.lower().endswith(".csv"):
            continue
        if name.lower() == "links_index.csv" or ".recovery-" in name.lower():
            continue
        files.append(path)
    return files


def save_products(products, path):
    """按给定顺序原子写入商品汇总 JSON（UTF-8, indent=2）。"""
    payload = [product.to_dict() for product in products]

    def write(tmp):
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    replace_file(path, write, ".json")


def find_browser_path(explicit=""):
    candidates = [
        explicit, os.environ.get("CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return ""


def create_browser(proxy, browser_path=""):
    try:
        from DrissionPage import Chromium, ChromiumOptions
    except ImportError as e:
        raise RuntimeError("缺少 DrissionPage，请先执行: pip install DrissionPage") from e
    path = find_browser_path(browser_path)
    if not path:
        raise RuntimeError("找不到 Chrome/Edge，可用 browser_path 指定，或设置环境变量 CHROME_PATH")
    options = ChromiumOptions()
    options.set_browser_path(path)
    options.incognito(on_off=True)
    if proxy:
        options.set_argument(f"--proxy-server={proxy}")
    last_error = None
    for attempt in range(BROWSER_START_RETRIES):
        port = random.randint(*PORT_RANGE)
        options.set_local_port(port)
        try:
            chrome = Chromium(options)
            log(f"浏览器启动成功，端口: {port}")
            return chrome
        except Exception as e:
            last_error = e
            log(f"端口 {port} 启动失败 ({attempt + 1}/{BROWSER_START_RETRIES}): {e}")
    raise RuntimeError(f"无法启动浏览器: {last_error}")


class ProductRunner:
    """逐域名采集：断点续采已有汇总，仅新增/待补采商品发请求，分批原子落盘。"""

    def __init__(self, project_dir, json_dir, options, failures):
        self.project_dir = project_dir
        self.json_dir = json_dir
        self.options = options
        self.failures = failures
        self.chrome = None
        self.tab = None
        self.written = 0

    def close(self):
        if self.chrome is not None:
            try:
                log("  正在关闭浏览器...")
                self.chrome.quit()
            except Exception as exc:
                log(f"  关闭浏览器失败: {exc}")
            self.chrome = None
        self.tab = None

    def _ensure_tab(self):
        if self.tab is None:
            self.chrome = create_browser(self.options["proxy"], self.options["browser_path"])
            self.tab = self.chrome.latest_tab
        return self.tab

    def _load_existing(self, analysis_path):
        """返回 {json_url: Product}；文件不存在返回 {}，格式非法抛 ValueError（禁止覆盖）。"""
        if not os.path.exists(analysis_path):
            return {}
        try:
            with open(analysis_path, encoding="utf-8") as source:
                existing = json.load(source)
        except ValueError as exc:
            raise ValueError(f"汇总 JSON 格式错误，未覆盖：{analysis_path}（{exc}）") from exc
        if not isinstance(existing, list):
            raise ValueError(f"汇总 JSON 格式错误，未覆盖：{analysis_path}")
        try:
            products = [Product.from_dict(
                row, strict=True, keep_images=self.options["keep_description_images"],
                keep_tables=self.options["keep_description_tables"],
                description_ul=self.options["description_to_ul"]) for row in existing]
        except ProductDataError as exc:
            raise ValueError(f"汇总 JSON 格式错误，未覆盖：{analysis_path}（{exc}）") from exc

        saved, seen, cleaned = {}, {}, False
        for row, product in zip(existing, products):
            key = to_shopify_json_url(row["url"])
            if key in seen:
                previous = dict(seen[key], url=normalize_request_url(seen[key]["url"]))
                current = dict(row, url=normalize_request_url(row["url"]))
                if previous != current:
                    raise ValueError(f"汇总 JSON 同一商品记录内容冲突，未覆盖：{analysis_path}")
                cleaned = True
                continue
            seen[key] = row
            if self.options["use_standard_sizes"]:
                for dimension in product.options:
                    if is_size_name(dimension.name) and isinstance(dimension.values, list):
                        standard = standardize_size_values(dimension.values)
                        if standard != dimension.values:
                            dimension.values = standard
                            product.option_counts[dimension.name] = len(standard)
                            cleaned = True
                        if dimension.values:
                            product.size_mode = "standard"
            if product.currency and product.currency != "USD":
                product.price, product.compare_at_price, product.currency = prices_to_usd(
                    product.price, product.compare_at_price, product.currency, project_dir=self.project_dir)
            saved[key] = product
            normalized = product.to_dict()
            if needs_description_refresh(row, self.options["keep_description_images"],
                                         self.options["keep_description_tables"]):
                policy_fields = {"body_html", "description_image_mode", "description_table_mode"}
                normalized = {k: v for k, v in normalized.items() if k not in policy_fields}
                original = {k: v for k, v in row.items() if k not in policy_fields}
            else:
                original = row
            if normalized != original:
                cleaned = True
        if cleaned:
            save_products(saved.values(), analysis_path)
            log(f"  已规范化或合并已有汇总数据（{len(saved)} 条）")
        return saved

    def run_file(self, fpath):
        """采集一个域名；返回 (成功数, 汇总商品数, 失败数)。致命异常向上抛出由调用方记失败。"""
        fname = os.path.basename(fpath)
        stem = os.path.splitext(fname)[0]
        analysis_dir = os.path.join(self.json_dir, "Data Analysis")
        os.makedirs(analysis_dir, exist_ok=True)
        analysis_path = os.path.join(analysis_dir, stem + ".json")
        targets = read_targets_from_csv(fpath)
        groups, duplicates = group_targets_by_json_url(targets)
        total = len(groups)
        log("")
        log("=" * 50)
        log(fname)
        log(f"  共 {total} 个唯一商品（跳过 {duplicates} 个重复）")
        if not total:
            log("  无商品，跳过")
            return 0, 0, 0

        saved = self._load_existing(analysis_path)
        repairs = set()
        for json_url, product in saved.items():
            if json_url in groups:
                row = product.to_dict()
                if (needs_option_refresh(row, self.options["use_standard_sizes"])
                        or needs_description_refresh(row, self.options["keep_description_images"],
                                                     self.options["keep_description_tables"])
                        or (row.get("gallery_skip_positions") != self.options["skip_image_positions"]
                            if "gallery_skip_positions" in row else bool(self.options["skip_image_positions"]))
                        or self.options["refresh_existing"] or not product.currency):
                    repairs.add(json_url)
        if repairs:
            log(f"  选项/尺码/描述/相册策略/币种或强制刷新需要更新：{len(repairs)} 个商品将重新采集")
        todo = [(url, group) for url, group in groups.items() if url not in saved or url in repairs]
        log(f"  断点续传: 已保存 {total - len(todo)} 个商品")
        completed_saved = getattr(self, "_completed_saved", 0)
        self.written = completed_saved + sum(1 for key in groups if key in saved)
        if not todo:
            return 0, total, 0

        pending = {}
        last_flush = time.monotonic()
        success = fail = 0

        def flush(force=False):
            nonlocal saved, pending, last_flush
            if not pending:
                return
            if not force and len(pending) < FLUSH_EVERY and time.monotonic() - last_flush < FLUSH_INTERVAL:
                return
            candidate = dict(saved)
            candidate.update(pending)
            ordered = [candidate[key] for key in groups if key in candidate]
            ordered.extend(product for key, product in candidate.items() if key not in groups)
            save_products(ordered, analysis_path)
            batch, saved, pending = len(pending), candidate, {}
            self.written = completed_saved + sum(1 for key in groups if key in saved)
            last_flush = time.monotonic()
            log(f"  已批量保存 {len(saved)} 个商品（本次写入 {batch} 条）")

        try:
            for index, (json_url, group) in enumerate(todo, 1):
                log(f"  [{index}/{len(todo)}] {group['title']}")
                status, data, retried, failure = 0, None, False, ""
                while True:
                    try:
                        tab = self._ensure_tab()
                        status, data = fetch_json(tab, json_url)
                    except Exception as exc:
                        status, data = 0, None
                        failure = f"请求异常：{exc}"
                        self.close()
                    else:
                        failure = ("未监听到响应" if status == 0 else
                                   "HTTP 200，但无有效 JSON" if status == 200 else f"HTTP {status}")
                    if status == 200 and data:
                        break
                    if retried:
                        log(f"    {failure}，已重试一次，放弃：{json_url}")
                        break
                    retried = True
                    log(f"    {failure}，{TRANSIENT_RETRY_DELAY}秒后重试一次：{json_url}")
                    time.sleep(TRANSIENT_RETRY_DELAY)
                if status == 200 and data:
                    try:
                        pending[json_url] = parse_product_object(
                            data, url=group["original_url"],
                            title=data["product"].get("title", ""), fennei=group["title"],
                            options=self.options, md5=group.get("md5", ""),
                            project_dir=self.project_dir,
                        )
                        success += 1
                    except Exception as exc:
                        fail += 1
                        self.failures.append(f"{fname} | {json_url} | 解析失败：{exc}")
                        log(f"    解析失败: {exc}")
                    else:
                        try:
                            flush()
                        except Exception as exc:
                            log(f"    暂存写入失败，保留待写批次并在收尾重试：{exc}")
                        log(f"    采集与解析成功: {stem}.json")
                else:
                    fail += 1
                    self.failures.append(f"{fname} | {json_url} | {failure}")
                    log(f"    采集失败（{failure}）：{json_url}")
                time.sleep(DELAY)
        finally:
            try:
                flush(force=True)
            except Exception as exc:
                fail += 1
                self.failures.append(f"{fname}：批量收尾保存失败：{exc}")
                log(f"  批量收尾保存失败: {exc}")
        return success, sum(1 for key in groups if key in saved), fail

    def run(self):
        files = collect_input_files(self.json_dir)
        if not files:
            raise ValueError(f"Json 目录没有域名链接文件：{self.json_dir}（请先运行 collect_links.py）")
        grand_success = grand_saved = grand_fail = 0
        self._completed_saved = 0
        try:
            for fpath in files:
                fname = os.path.basename(fpath)
                try:
                    success, saved_total, fail = self.run_file(fpath)
                except KeyboardInterrupt:
                    raise
                except Exception as exc:
                    self.failures.append(f"{fname}：{exc}")
                    log(f"\n[{fname}] 发生异常：{exc}")
                    continue
                grand_success += success
                grand_saved += saved_total
                grand_fail += fail
                self.written = grand_saved
                self._completed_saved = grand_saved
                if fail:
                    self.failures.append(f"{fname}：{fail} 个失败")
                log(f"  {fname}: 采集成功 {success}，失败 {fail}，汇总已有 {saved_total} 条")
        finally:
            self.close()
        self.written = grand_saved
        log("")
        log(f"总计：{grand_success} 成功，{grand_fail} 失败，{grand_saved} 条数据")
        return grand_saved


# =====================================================================
# 控制台输入与入口
# =====================================================================

def read_block(prompt):
    """打印提示后逐行读取控制台输入，遇到空行或 EOF 结束。"""
    print(prompt, flush=True)
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if not line.strip():
            break
        lines.append(line)
    return "\n".join(lines)


def ask_project():
    """读项目路径（默认脚本目录），返回 (项目目录, Json 目录)。路径本身以 Json 结尾时直接当 Json 目录。"""
    default = os.path.dirname(os.path.abspath(__file__))
    try:
        raw = input(f"请输入项目路径（直接回车使用 {default}）：").strip().strip('"').strip("'")
    except EOFError:
        raw = ""
    path = os.path.abspath(raw or default)
    if os.path.isfile(path):
        raise ValueError(f"路径是文件而不是目录：{path}")
    if os.path.basename(path).lower() == "json":
        return os.path.dirname(path), path
    return path, os.path.join(path, "Json")


def parse_options(text, defaults):
    """解析选项字典（Python 字面量或 JSON），空输入返回默认值；非字典报错。"""
    raw = (text or "").strip()
    if not raw:
        return dict(defaults)
    for loader in (ast.literal_eval, json.loads):
        try:
            parsed = loader(raw)
        except Exception:
            continue
        if isinstance(parsed, dict):
            options = dict(defaults)
            options.update(parsed)
            return options
    raise ValueError("选项不是合法的字典格式")


def validate_positions(positions):
    if not isinstance(positions, (list, tuple)) or not all(
            isinstance(p, int) and not isinstance(p, bool) and p != 0 for p in positions):
        raise ProductDataError("跳图位置必须是非零整数列表")
    return list(dict.fromkeys(positions))


def normalize_options(options):
    """校验并整理选项类型。"""
    result = dict(DEFAULT_OPTIONS)
    unknown = set(options or {}) - set(DEFAULT_OPTIONS)
    if unknown:
        raise ValueError(f"未知选项：{', '.join(sorted(unknown))}")
    result.update(options or {})
    positions = result.get("skip_image_positions")
    result["skip_image_positions"] = validate_positions(positions)
    for key in ("use_standard_sizes", "keep_description_images", "keep_description_tables", "description_to_ul", "refresh_existing"):
        if not isinstance(result[key], bool):
            raise ValueError(f"{key} 必须是 true/false，而不是字符串或数字")
    result["browser_path"] = str(result.get("browser_path") or "")
    proxy = result.get("proxy", DEFAULT_PROXY)
    result["proxy"] = "" if proxy is None else str(proxy)
    return result


def main():
    try:
        project, json_dir = ask_project()
    except (ValueError, OSError) as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    try:
        raw_text = read_block('请输入选项字典（可空，直接回车使用默认；如 {"skip_image_positions": [1, -1], "use_standard_sizes": false}）：')
        options = normalize_options(parse_options(raw_text, DEFAULT_OPTIONS))
    except ValueError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2

    if not os.path.isdir(json_dir):
        print(f"错误：Json 目录不存在：{json_dir}", file=sys.stderr)
        return 2
    log(f"项目目录: {project}")
    log(f"选项: {options}")
    failures = []
    runner = ProductRunner(project, json_dir, options, failures)
    try:
        saved_total = runner.run()
    except KeyboardInterrupt:
        log("收到中断，已保存已采集结果")
        failures.append("采集被用户中断")
        runner.close()
        saved_total = runner.written
    except Exception as exc:
        log(f"发生异常: {exc}")
        failures.append(str(exc))
        saved_total = 0

    analysis_dir = os.path.join(json_dir, "Data Analysis")
    fail_path = os.path.join(analysis_dir, "_stage02_failures.txt")
    if failures:
        os.makedirs(analysis_dir, exist_ok=True)
        replace_file(fail_path, lambda tmp: Path(tmp).write_text("\n".join(failures), encoding="utf-8"), ".txt")
        for item in failures:
            log(f"警告: {item}")
        log(f"失败清单: {fail_path}")
    elif os.path.exists(fail_path):
        try:
            os.remove(fail_path)
        except OSError:
            pass

    if failures:
        return 3 if saved_total > 0 else 1
    if saved_total <= 0:
        log("错误：没有可用的商品数据")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
