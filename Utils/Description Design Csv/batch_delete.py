# -*- coding: utf-8 -*-
"""描述段落的纯文本匹配与批量删除（CSV 版独立实现）。

用户在源码区选中一段文字 → 定位它所属的块级“段” → 以该段的纯文本
（剥标签、还原实体、压缩空白）作为匹配 key → 跨行按 key 比对，
忽略 <br>/<span> 等标签写法差异 → 删除命中的整段原始 HTML。

本模块只处理字符串，不依赖 tkinter。
"""

import re
from html import unescape

# 视为“一段”的块级标签：内容段，不含 div/section 这类容器，避免整块吞掉多个段。
SEGMENT_TAGS = (
    "p", "li", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "dt", "dd", "figcaption", "pre",
)
_TAG_ALT = "|".join(SEGMENT_TAGS)
_SEG_RE = re.compile(r"<(?P<t>%s)\b[^>]*>.*?</(?P=t)\s*>" % _TAG_ALT, re.I | re.S)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# WooCommerce 中只有 variable / simple 自带 Description；variation 通常为空。
TARGET_TYPES = ("variable", "simple")


def is_target_type(type_value):
    """商品类型是否属于需要统计的 variable / simple（大小写不敏感）。"""
    return str(type_value or "").strip().lower() in TARGET_TYPES


def plain_text(fragment):
    """把一段 HTML 归一化为纯文本：剥标签、还原实体、压缩空白、去首尾。"""
    if not fragment:
        return ""
    text = _ANY_TAG_RE.sub("", str(fragment))
    return _WS_RE.sub(" ", unescape(text)).strip()


def split_segments(html):
    """把描述拆成段，返回 [(raw, plain, start, end), ...]。"""
    if not html:
        return []
    return [(m.group(0), plain_text(m.group(0)), m.start(), m.end())
            for m in _SEG_RE.finditer(str(html))]


def segment_at(html, start, end=None):
    """按字符偏移定位选区所在的段，返回 (raw, plain, start, end)；找不到返回 None。"""
    if not html:
        return None
    if end is None:
        end = start
    segs = split_segments(html)
    for seg in segs:
        if seg[2] <= start < seg[3]:
            return seg
    for seg in segs:
        if start <= seg[2] and seg[3] <= end:
            return seg
    best, best_overlap = None, 0
    for seg in segs:
        overlap = min(end, seg[3]) - max(start, seg[2])
        if overlap > best_overlap:
            best, best_overlap = seg, overlap
    return best if best_overlap > 0 else None


def segments_in_range(html, start, end):
    """返回与选区 [start, end) 有交集的所有段，按原文顺序、去重。"""
    if not html or end <= start:
        return []
    out = []
    for seg in split_segments(html):
        seg_start, seg_end = seg[2], seg[3]
        if seg_start < end and seg_end > start and seg[1] and seg not in out:
            out.append(seg)
    return out


def matching_segments(html, key):
    """返回描述里纯文本等于 key 的所有段 [(raw, start, end), ...]。"""
    if not html or not key:
        return []
    return [(m.group(0), m.start(), m.end())
            for m in _SEG_RE.finditer(str(html))
            if plain_text(m.group(0)) == key]


def contains_key(html, key):
    """描述里是否含有纯文本等于 key 的段。"""
    return bool(matching_segments(html, key))


def remove_segments(html, key):
    """删除描述里所有纯文本等于 key 的段，返回 (新描述, 删除段数)。"""
    if not html or not key:
        return (html or ""), 0
    count = [0]

    def repl(match):
        if plain_text(match.group(0)) == key:
            count[0] += 1
            return ""
        return match.group(0)

    return _SEG_RE.sub(repl, str(html)), count[0]


# ----------------------------------------------------------------------
# 关键词模式：选区的实际文字作为 keyword，命中“纯文本包含该词”的段
# ----------------------------------------------------------------------
def _keyword_norm(keyword):
    return _WS_RE.sub(" ", str(keyword or "")).strip().lower()


def matching_segments_containing(html, keyword):
    """返回描述里纯文本包含 keyword 的所有段 [(raw, start, end), ...]（忽略大小写）。"""
    if not html:
        return []
    kw = _keyword_norm(keyword)
    if not kw:
        return []
    return [(m.group(0), m.start(), m.end())
            for m in _SEG_RE.finditer(str(html))
            if kw in plain_text(m.group(0)).lower()]


def contains_keyword(html, keyword):
    """描述里是否存在纯文本包含 keyword 的段。"""
    return bool(matching_segments_containing(html, keyword))


def remove_segments_containing(html, keyword):
    """删除描述里所有纯文本包含 keyword 的段，返回 (新描述, 删除段数)。"""
    if not html:
        return (html or ""), 0
    kw = _keyword_norm(keyword)
    if not kw:
        return str(html), 0
    count = [0]

    def repl(match):
        if kw in plain_text(match.group(0)).lower():
            count[0] += 1
            return ""
        return match.group(0)

    return _SEG_RE.sub(repl, str(html)), count[0]
