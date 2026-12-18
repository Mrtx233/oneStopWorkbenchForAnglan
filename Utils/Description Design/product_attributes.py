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
    """把逗号分隔的属性值规整成 ", " 分隔（Blue,Pink -> Blue, Pink）。"""
    parts = [p.strip() for p in str(raw or "").split(",")]
    return ", ".join(p for p in parts if p)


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
