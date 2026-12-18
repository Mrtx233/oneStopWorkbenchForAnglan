# -*- coding: utf-8 -*-
"""商品描述批量新增内容的纯逻辑（供描述编辑器调用）。

与 batch_delete.py 对称：那边按纯文本 key 删除段落，这边把一段新内容
追加到商品描述末尾，并以纯文本比对判断"是否已包含"，避免重复新增。

本模块只处理字符串，不依赖 tkinter，便于单独测试。
"""

import re

from batch_delete import plain_text, split_segments, contains_key
from html_format import normalize_html

# 判断输入是否已经包含真实 HTML 标签（避免把 "1 < 2" 这类纯文本误判为标签）。
_TAG_RE = re.compile(r"<[a-zA-Z/][^>]*>")


def normalize_block(text):
    """规整待新增内容：去首尾空白；纯文本自动包成 <p>...</p> 并压缩空白。

    HTML 输入统一走 normalize_html 规整为紧凑单行，消除粘贴内容自带的换行/Tab 缩进。
    """
    s = str(text or "").strip()
    if not s:
        return ""
    if not _TAG_RE.search(s):
        s = re.sub(r"\s+", " ", s)
        return "<p>%s</p>" % s
    return normalize_html(s)


def content_keys(block):
    """把待新增内容拆成块级段的纯文本 key 列表（按出现顺序去重）。"""
    keys = []
    for _raw, plain, _s, _e in split_segments(block):
        if plain and plain not in keys:
            keys.append(plain)
    return keys


def has_content(html, block):
    """描述是否已包含待新增内容（纯文本比对，忽略标签写法差异）。

    - 内容含块级段（<p>/<li> 等）：要求所有段都已存在；
    - 内容是纯文本或纯内联标签：用整块纯文本做子串判断。
    """
    block = normalize_block(block)
    if not block:
        return False
    keys = content_keys(block)
    if keys:
        return all(contains_key(html, k) for k in keys)
    text = plain_text(block)
    return bool(text) and text in plain_text(html)


def append_content(html, block):
    """把 block 追加到描述末尾；描述已含该内容时原样返回。

    返回 (新描述, 是否追加)。追加后整条描述会做一次规整（紧凑单行）。
    """
    block = normalize_block(block)
    if not block:
        return (html or ""), False
    html = html or ""
    if has_content(html, block):
        return html, False
    return normalize_html(html + block), True
