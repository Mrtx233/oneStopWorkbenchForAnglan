# -*- coding: utf-8 -*-
"""从 CSV 的 Name / Attribute 列生成描述开头的商品属性列表 HTML。

例如：
    Name: Exquisite Sleeveless Embroidered Hollow Lace Top
    Color: Blue, Pink, White, Black, Yellow
    Size: S, M, L, XL
会生成：
    <ul><li>Name: ...</li><li>Color: ...</li><li>Size: ...</li></ul>

本模块只处理字符串，不依赖 tkinter，便于单独测试。
"""

import re
from html import escape

from html_format import normalize_html

_ATTR_NAME_RE = re.compile(r"^attribute\s+(\d+)\s+name$", re.I)
_ATTR_VALUE_RE = re.compile(r"^attribute\s+(\d+)\s+value\(s\)$", re.I)


def attribute_columns(header):
    """按 Attribute 序号返回 [(name_idx, value_idx), ...]；缺值列的对跳过。"""
    names, values = {}, {}
    for i, col in enumerate(header):
        label = str(col).strip()
        m = _ATTR_NAME_RE.match(label)
        if m:
            names[int(m.group(1))] = i
            continue
        m = _ATTR_VALUE_RE.match(label)
        if m:
            values[int(m.group(1))] = i
    return [(names[n], values[n]) for n in sorted(names) if n in values]


def format_attribute_values(raw):
    """把属性值规整为 ", " 分隔；支持逗号分隔字符串或列表/元组。"""
    if isinstance(raw, (list, tuple)):
        parts = [str(p).strip() for p in raw]
    else:
        parts = [p.strip() for p in str(raw or "").split(",")]
    return ", ".join(p for p in parts if p)


def option_attribute_pairs(options):
    """从 JSON 的 options 提取 [(属性名, 值列表), ...]。

    options 形如 [{"Color": {"Blue": 图片URL, ...}}, {"Size": ["S", "M", ...]}]：
    字典键按原顺序作为颜色值，列表直接作为属性值。
    """
    pairs = []
    if not isinstance(options, list):
        return pairs
    for entry in options:
        if not isinstance(entry, dict):
            continue
        for name, values in entry.items():
            attr_name = str(name or "").strip()
            if not attr_name:
                continue
            if isinstance(values, dict):
                vals = [str(v).strip() for v in values.keys()]
            elif isinstance(values, (list, tuple)):
                vals = [str(v).strip() for v in values]
            elif values is None:
                vals = []
            else:
                vals = [str(values).strip()]
            vals = [v for v in vals if v]
            if vals:
                pairs.append((attr_name, vals))
    return pairs


def build_attribute_block(name, attribute_pairs):
    """生成属性 <ul> 块；无有效内容返回空串。

    attribute_pairs 为 [(属性名, 原始属性值串), ...]。
    """
    items = []
    name = str(name or "").strip()
    if name:
        items.append("Name: " + escape(name, quote=False))
    for attr_name, raw_values in attribute_pairs:
        attr_name = str(attr_name or "").strip()
        values = format_attribute_values(raw_values)
        if attr_name and values:
            items.append(f"{escape(attr_name, quote=False)}: {escape(values, quote=False)}")
    if not items:
        return ""
    return "<ul>%s</ul>" % "".join(f"<li>{item}</li>" for item in items)


def prepend_block(html, block):
    """把 block 放到描述最前面并规整为紧凑单行；block 为空时原样返回。"""
    block = str(block or "").strip()
    if not block:
        return str(html or "")
    return normalize_html(block + str(html or ""))
