# -*- coding: utf-8 -*-
"""商品描述 HTML 的格式化（美化）与压缩（还原单行）。

设计目标：format_html → minify_html 必须逐字节还原原串（可逆），
且格式化不改变 HTML 语义/渲染。

做法：
- 用 HTMLParser 把片段拆成 token（开始/结束/自闭合标签、文本、实体、注释、声明）。
- format：仅在“块级标签”边界插入换行与缩进；行内标签与其间文本保持原样，
  因为行内元素之间的空白会影响渲染且文本内空格有意义（如 “Fabric Name: ”）。
- minify：仅移除“换行符 + 其后行首缩进空格”，这正是 format 注入的部分；
  文本节点中的普通空格一律保留。

目标 CSV 实测：标签之间没有任何空白（>\\s+< 命中 0），因此上述规则可逆。
"""

from html.parser import HTMLParser

# 块级标签：这些标签独占一行；其边界可安全插入换行（块级之间的空白会被浏览器折叠，不影响渲染）。
BLOCK_TAGS = {
    "p", "div", "section", "article", "header", "footer", "main", "nav", "aside",
    "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "dl", "dt", "dd",
    "blockquote", "pre", "figure", "figcaption", "hr",
    "table", "thead", "tbody", "tfoot", "tr", "td", "th",
    "spz-accordion",
}
# 空元素：<br> 等没有闭合标签，输出后不增加缩进层级。
VOID_TAGS = {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "source", "wbr"}
# 预格式化元素：内部文本空白有语义，format 时其内部不插入换行/缩进。
PRESERVE_TAGS = {"pre", "textarea"}

INDENT = "  "  # 每级缩进两个空格


def _render_tag(tag, attrs, self_closing=False):
    """把标签还原成原始写法（属性保持解析器给出的顺序与值）。"""
    parts = []
    for name, value in attrs:
        if value is None:
            parts.append(name)
        else:
            parts.append(f'{name}="{value}"')
    inner = " ".join(parts)
    if self_closing:
        return f"<{tag}{' ' + inner if inner else ''}/>"
    return f"<{tag}{' ' + inner if inner else ''}>"


class _Formatter(HTMLParser):
    """行缓冲模型：块级标签分行、内容与闭合标签同行、块之间换行。

    need_break 表示“刚结束一个块，下一个块/父级闭合前应换行”，
    这样 <p>x</p> 保持单行，而 <div><p>x</p></div> 会展开成三行。
    """

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.lines = []
        self.indent = 0
        self._preserve_depth = 0
        self._need_break = False

    def _new_line(self):
        if self.lines and self.lines[-1] != "":
            self.lines.append("")
        self._need_break = False

    def _append(self, text):
        if not self.lines:
            self.lines.append("")
        self.lines[-1] += text

    def _line_indent(self):
        if self.lines and self.lines[-1] == "":
            self.lines[-1] = INDENT * self.indent

    def _start_block(self, raw, void=False):
        self._new_line()
        self._line_indent()
        self._append(raw)
        if not void:
            self.indent += 1
        self._need_break = False

    def _start_inline(self, raw):
        if self._need_break:
            self._new_line()
            self._line_indent()
        self._append(raw)
        self._need_break = False

    def _end_block(self, raw):
        self.indent = max(0, self.indent - 1)
        if self._need_break:
            self._new_line()
            self._line_indent()
        self._append(raw)
        self._need_break = True

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in PRESERVE_TAGS:
            self._preserve_depth += 1
        raw = _render_tag(tag, attrs)
        if self._preserve_depth:
            self._append(raw)
        elif tag in BLOCK_TAGS:
            self._start_block(raw, void=tag in VOID_TAGS)
        else:
            self._start_inline(raw)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        raw = _render_tag(tag, attrs, self_closing=True)
        if self._preserve_depth or tag not in BLOCK_TAGS:
            self._start_inline(raw)
        else:
            self._start_block(raw, void=True)

    def handle_endtag(self, tag):
        tag = tag.lower()
        raw = f"</{tag}>"
        if tag in PRESERVE_TAGS:
            self._preserve_depth = max(0, self._preserve_depth - 1)
        if tag in BLOCK_TAGS and not self._preserve_depth:
            self._end_block(raw)
        else:
            self._append(raw)

    def handle_data(self, data):
        if data:
            self._append(data)

    def handle_entityref(self, name):
        self._append(f"&{name};")

    def handle_charref(self, name):
        self._append(f"&#{name};")

    def handle_comment(self, data):
        self._new_line()
        self._line_indent()
        self._append(f"<!--{data}-->")
        self._need_break = True

    def handle_decl(self, decl):
        self._new_line()
        self._line_indent()
        self._append(f"<!{decl}>")
        self._need_break = True

    def result(self):
        return "\n".join(self.lines)


class _Minifier(HTMLParser):
    """把格式化后的多行 HTML 压回单行，仅移除格式化注入的换行与行首缩进。"""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.parts = []
        self._preserve_depth = 0

    def _add(self, s):
        if s:
            self.parts.append(s)

    def _clean_break(self, s):
        # 移除换行及其后紧跟的缩进空格；\r\n 一并处理。
        return re_sub(r"\r?\n[ \t]*", "", s)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in PRESERVE_TAGS:
            self._preserve_depth += 1
        self._add(self._clean_break(_render_tag(tag, attrs)))

    def handle_startendtag(self, tag, attrs):
        self._add(self._clean_break(_render_tag(tag, attrs, self_closing=True)))

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in PRESERVE_TAGS:
            self._preserve_depth = max(0, self._preserve_depth - 1)
        self._add(self._clean_break(f"</{tag}>"))

    def handle_data(self, data):
        # 在 pre/textarea 内保留原始空白；否则只去掉“纯换行缩进”文本节点。
        if self._preserve_depth:
            self._add(data)
        else:
            cleaned = self._clean_break(data)
            # 若整个文本节点只是缩进空白（格式化产生），丢弃；否则保留其原始内容。
            if cleaned.strip() == "" and ("\n" in data or "\r" in data):
                return
            self._add(cleaned)

    def handle_entityref(self, name):
        self._add(f"&{name};")

    def handle_charref(self, name):
        self._add(f"&#{name};")

    def handle_comment(self, data):
        self._add(self._clean_break(f"<!--{data}-->"))

    def handle_decl(self, decl):
        self._add(self._clean_break(f"<!{decl}>"))

    def result(self):
        return "".join(self.parts)


import re as _re


def re_sub(pattern, repl, text):
    return _re.sub(pattern, repl, text)


def format_html(html):
    """把单行 HTML 格式化为多行缩进（块级标签分行，行内内容保持内联）。"""
    if not html:
        return ""
    p = _Formatter()
    try:
        p.feed(html)
        p.close()
        return p.result()
    except Exception:
        return html  # 解析异常时原样返回，绝不损坏内容


def minify_html(html):
    """把格式化后的多行 HTML 压缩回单行（移除格式化注入的换行与缩进）。"""
    if not html:
        return ""
    p = _Minifier()
    try:
        p.feed(html)
        p.close()
        return p.result()
    except Exception:
        # 兜底：非解析式地移除换行+行首缩进，尽量还原单行。
        return _re.sub(r"\r?\n[ \t]*", "", html)


def normalize_html(html):
    """把描述 HTML 规整为统一的紧凑单行形式（先格式化重排，再压缩回单行）。

    用于消除粘贴 HTML 自带的换行、Tab 缩进等空白，使描述与其余商品一致；
    对原本规范的单行 HTML 幂等（format → minify 可逆），解析异常时退回 minify 兜底。
    """
    if not html:
        return ""
    return minify_html(format_html(str(html)))
