# -*- coding: utf-8 -*-
"""商品描述 HTML 的两种渲染实现。

1) HtmlRenderer：把常见标签映射为 tkinter Text 的字体/缩进，做“近似所见即所得”预览。
   支持表格（等宽字体 + Unicode 框线）、列表、标题、行内样式、spz-accordion 等。
2) build_browser_html：生成完整 HTML 文档供系统浏览器打开，得到精确渲染效果
   （含 <spz-accordion> 手风琴的折叠行为、表格与基础商品页样式）。
"""

import re
import unicodedata
from html.parser import HTMLParser

# 近似渲染的标签样式表：tag -> (字号, 粗体, 斜体, 块级换行级别)
# 换行级别：0 行内；1 段前换行；2 段前换行 + 段后空行
_HEADINGS = {"h1": (18, True, False, 2), "h2": (16, True, False, 2),
             "h3": (14, True, False, 2), "h4": (12, True, False, 2),
             "h5": (11, True, False, 2), "h6": (11, True, False, 2)}
_INLINE = {
    "strong": (0, True, False, 0), "b": (0, True, False, 0),
    "em": (0, False, True, 0), "i": (0, False, True, 0),
    "u": (0, False, False, 0),
}
_BLOCK = {
    "p": (0, False, False, 2), "div": (0, False, False, 1),
    "section": (0, False, False, 1), "article": (0, False, False, 1),
    "ul": (0, False, False, 1), "ol": (0, False, False, 1),
    "dl": (0, False, False, 1),
    "blockquote": (0, False, False, 2), "header": (0, False, False, 1),
    "footer": (0, False, False, 1), "figure": (0, False, False, 1),
    "details": (0, False, False, 1),
}
# 定义列表项 / 手风琴标题等“小块”，段前换行但不额外空行
_MINOR_BLOCK = {"dt": 1, "dd": 1, "figcaption": 1, "summary": 1}


def _display_width(s):
    """字符串的终端显示宽度：东亚全角/宽字符按 2 列计。"""
    w = 0
    for ch in s:
        w += 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
    return w


def _pad_display(s, width):
    """按显示宽度在右侧补空格。"""
    return s + " " * max(0, width - _display_width(s))


def _clip_display(s, width):
    """按显示宽度截断，截断处用 … 表示。"""
    if _display_width(s) <= width:
        return s
    out, w = "", 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1
        if w + cw > width - 1:
            break
        out += ch
        w += cw
    return out + "…"


class _TableBuilder(HTMLParser):
    """把 <table> 内部解析成行/单元格结构，含 colspan 与表头标记。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self._row = None
        self._cell = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        tag = tag.lower()
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            try:
                span = max(1, int(attrs.get("colspan", "1")))
            except (TypeError, ValueError):
                span = 1
            self._cell = {"text": [], "span": span, "header": tag == "th"}
        elif tag == "br" and self._cell is not None:
            self._cell["text"].append(" ")

    def handle_data(self, data):
        if self._cell is not None and data:
            self._cell["text"].append(re.sub(r"\s+", " ", data))

    def handle_entityref(self, name):
        if self._cell is not None:
            self._cell["text"].append({"nbsp": " ", "amp": "&", "lt": "<",
                                       "gt": ">", "quot": '"'}.get(name, f"&{name};"))

    def handle_charref(self, name):
        if self._cell is not None:
            try:
                code = int(name[1:], 16) if name.lower().startswith("x") else int(name)
                self._cell["text"].append(chr(code))
            except Exception:
                pass

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("td", "th") and self._cell is not None:
            if self._row is not None:
                self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def render(self, max_col_width=26, max_cols=10):
        """生成 [(tag_key, line), ...]；用等宽字体 tag 呈现框线表格。"""
        if not self.rows:
            return []
        # 逻辑列数（按 colspan 展开），限制上限防止超宽
        ncol = 0
        for row in self.rows:
            ncol = max(ncol, sum(c["span"] for c in row))
        ncol = max(1, min(ncol, max_cols))

        # 每列宽度：跨列单元格的宽度均摊到覆盖的列上
        widths = [1] * ncol
        for row in self.rows:
            ci = 0
            for c in row:
                span = min(c["span"], ncol - ci)
                if span <= 0:
                    break
                text = "".join(c["text"]).strip()
                per = max(1, min(max_col_width, (_display_width(text) + span - 1) // span))
                for k in range(span):
                    widths[ci + k] = max(widths[ci + k], per)
                ci += span

        def border(left, mid, right):
            return left + mid.join("─" * (w + 2) for w in widths) + right

        def sep():
            return "├" + "┼".join("─" * (w + 2) for w in widths) + "┤"

        out = [("mono", border("┌", "┬", "┐") + "\n")]
        for ri, row in enumerate(self.rows):
            key = "monob" if any(c["header"] for c in row) else "mono"
            cells, ci = [], 0
            for c in row:
                span = min(c["span"], ncol - ci)
                if span <= 0:
                    break
                cw = sum(widths[ci:ci + span]) + 3 * span  # 该单元格占的总字符宽
                inner = cw - 3  # = 前导空格1 + 文本 + ' │'2 → 总宽 cw
                text = _clip_display("".join(c["text"]).strip(), inner)
                cells.append(" " + _pad_display(text, inner) + " │")
                ci += span
            # 补齐缺失列，保证每行总宽一致
            while ci < ncol:
                cells.append(" " + _pad_display("", widths[ci]) + " │")
                ci += 1
            out.append((key, "│" + "".join(cells) + "\n"))
            if ri == 0 and len(self.rows) > 1:
                out.append(("mono", sep() + "\n"))
        out.append(("mono", border("└", "┴", "┘") + "\n"))
        return out


class HtmlRenderer(HTMLParser):
    """把受支持的 HTML 片段转成 (tag_key, text) 片段列表，供 Text 组件插入。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._parts = []
        self._stack = []
        self._style = {"size": 10, "bold": False, "italic": False, "indent": 0}
        self._table = None

    # -- 公开接口 -----------------------------------------------------
    def parse(self, html):
        self._parts = []
        self._stack = []
        self._style = {"size": 10, "bold": False, "italic": False, "indent": 0}
        self._table = None
        if html:
            try:
                self.feed(html)
                self.close()
            except Exception:
                pass
        return self._parts

    def tag_specs(self, mono_font="Courier New"):
        """返回所有可能用到的 Text tag 配置（字体、缩进、段距）。"""
        specs = {}
        for size in (10, 11, 12, 14, 16, 18):
            for bold in (False, True):
                for italic in (False, True):
                    for indent in (0, 1, 2):
                        key = self._key(size, bold, italic, indent)
                        specs[key] = self._spec(size, bold, italic, indent)
        # 表格专用：等宽字体保证框线对齐
        specs["mono"] = {"font": (mono_font, 10), "spacing1": 3, "spacing3": 0}
        specs["monob"] = {"font": (mono_font, 10, "bold"), "spacing1": 3, "spacing3": 0}
        return specs

    # -- key / spec ---------------------------------------------------
    @staticmethod
    def _key(size, bold, italic, indent):
        return f"s{size}{'b' if bold else ''}{'i' if italic else ''}d{indent}"

    @staticmethod
    def _spec(size, bold, italic, indent):
        style = []
        if bold:
            style.append("bold")
        if italic:
            style.append("italic")
        # 用通用族名，实际字体由调用方 root.option 或默认字体决定；字号/字重足以区分层级。
        spec = {"font": ("TkDefaultFont", size, *style),
                "spacing1": 0, "spacing3": 2}
        if size >= 14:
            spec["spacing1"] = 8
            spec["spacing3"] = 6
        if indent:
            spec["lmargin1"] = 18 * indent
            spec["lmargin2"] = 18 * indent
        return spec

    def _key_current(self):
        s = self._style
        return self._key(s["size"], s["bold"], s["italic"], s["indent"])

    # -- 文本收集 -----------------------------------------------------
    def _emit(self, text, key=None):
        if not text:
            return
        self._parts.append((key or self._key_current(), text))

    def _newline(self, level=1):
        """规范化结尾换行，避免多余空行。"""
        while self._parts and self._parts[-1][1] == "\n":
            self._parts.pop()
        if level >= 1:
            self._parts.append((self._key_current(), "\n"))
        if level >= 2:
            self._parts.append((self._key_current(), "\n"))

    # -- HTMLParser 回调 ---------------------------------------------
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        # 表格内部交给 _TableBuilder 收集，忽略外层通用逻辑
        if tag == "table":
            if self._table is None:
                self._newline(1)
                self._table = _TableBuilder()
            return
        if self._table is not None:
            self._table.handle_starttag(tag, attrs)
            return
        if tag == "br":
            self._newline(1)
            return
        if tag == "hr":
            self._newline(2)
            self._emit("─" * 36)
            self._newline(2)
            return
        self._stack.append(dict(self._style))
        if tag in _HEADINGS:
            size, bold, italic, _ = _HEADINGS[tag]
            self._style.update(size=size, bold=bold, italic=italic)
            self._newline(2)
        elif tag in _INLINE:
            _, bold, italic, _ = _INLINE[tag]
            self._style["bold"] = self._style["bold"] or bold
            self._style["italic"] = self._style["italic"] or italic
        elif tag == "li":
            self._newline(1)
            self._style["indent"] = min(3, self._style["indent"] + 1)
            self._emit("• ")
        elif tag in _BLOCK:
            _, _, _, level = _BLOCK[tag]
            self._newline(level)
        elif tag in _MINOR_BLOCK:
            self._newline(_MINOR_BLOCK[tag])
        elif tag == "font":
            pass  # 商品描述里的 <font> 主要承载颜色，保持继承样式
        # span / spz-accordion 等按普通流处理

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if tag == "br":
            self._newline(1)
        elif tag == "hr":
            self._newline(2)
            self._emit("─" * 36)
            self._newline(2)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "table":
            if self._table is not None:
                for key, line in self._table.render():
                    self._parts.append((key, line))
                self._table = None
                self._newline(1)
            return
        if self._table is not None:
            self._table.handle_endtag(tag)
            return
        if tag in ("br", "hr", "img", "meta", "input", "col", "colgroup"):
            return
        if tag in _HEADINGS:
            self._newline(2)
        elif tag == "li":
            self._newline(1)
        elif tag in _BLOCK:
            _, _, _, level = _BLOCK[tag]
            self._newline(level if level >= 2 else 1)
        elif tag in _MINOR_BLOCK:
            self._newline(1)
        if self._stack:
            self._style = self._stack.pop()

    def handle_data(self, data):
        if self._table is not None:
            self._table.handle_data(data)
            return
        if not data:
            return
        text = re.sub(r"[\t\r\n]+", " ", data)
        text = re.sub(r" {2,}", " ", text)
        if text:
            self._emit(text)

    def handle_entityref(self, name):
        if self._table is not None:
            self._table.handle_entityref(name)
            return
        self._emit({"amp": "&", "nbsp": " ", "lt": "<", "gt": ">", "quot": '"'}.get(name, f"&{name};"))

    def handle_charref(self, name):
        if self._table is not None:
            self._table.handle_charref(name)
            return
        try:
            code = int(name[1:], 16) if name.lower().startswith("x") else int(name)
            self._emit(chr(code))
        except Exception:
            self._emit(f"&#{name};")


# ----------------------------------------------------------------------
# 浏览器精确预览
# ----------------------------------------------------------------------
_BROWSER_CSS = """*{box-sizing:border-box}
body{margin:0;padding:18px 20px;font-family:Arial,"Microsoft YaHei",sans-serif;color:#222;font-size:15px;line-height:1.65;background:#fff}
p{margin:0 0 12px}
h1,h2,h3,h4,h5{margin:18px 0 8px;line-height:1.3}
h1{font-size:22px}h2{font-size:20px}h3{font-size:17px}h4{font-size:15px}
ul,ol{margin:0 0 12px;padding-left:22px}
li{margin:3px 0}
strong,b{font-weight:700}
hr{border:0;border-top:1px solid #e5e5e5;margin:16px 0}
img{max-width:100%;height:auto}
table{border-collapse:collapse;margin:12px 0;font-size:14px;max-width:100%}
th,td{border:1px solid #d8d8d8;padding:6px 10px;text-align:left;vertical-align:top}
th{background:#f7f4ee;font-weight:700}
tr:nth-child(even) td{background:#fafafa}
figure{margin:12px 0}figcaption{color:#666;font-size:13px;margin-top:6px}
dl{margin:0 0 12px}dt{font-weight:700;margin-top:8px}dd{margin:2px 0 2px 20px}
details{margin:8px 0}summary{cursor:pointer;font-weight:700;padding:6px 0}
u{text-decoration:underline}
spz-accordion{display:block;margin:12px 0}
spz-accordion section{display:block;border:1px solid #e2e2e2;border-radius:4px;margin:8px 0;overflow:hidden}
spz-accordion section>div:first-child{padding:10px 14px;background:#f7f4ee;cursor:pointer;font-weight:700;border-bottom:1px solid #e2e2e2;user-select:none}
spz-accordion section>div:first-child::before{content:"\\25BE ";color:#8a7549}
spz-accordion section>div:first-child h3{margin:0;font-size:15px;display:inline}
spz-accordion section>div:last-child{padding:12px 14px}
spz-accordion section.collapsed>div:last-child{display:none}
spz-accordion section.collapsed>div:first-child{border-bottom:0}
spz-accordion section.collapsed>div:first-child::before{content:"\\25B8 "}
"""

_ACCORDION_JS = """(function(){
  var secs=document.querySelectorAll("spz-accordion section");
  for(var i=0;i<secs.length;i++){
    (function(sec){
      var head=sec.children[0];
      if(head){head.addEventListener("click",function(){sec.classList.toggle("collapsed");});}
    })(secs[i]);
  }
})();"""


def sanitize(html):
    """渲染前移除可执行内容，防止描述里的脚本在浏览器预览中执行。"""
    if not html:
        return ""
    s = str(html)
    s = re.sub(r"<script\b[^>]*>[\s\S]*?</script\s*>", "", s, flags=re.I)
    s = re.sub(r"<script\b[^>]*/>", "", s, flags=re.I)
    s = re.sub(r"\son\w+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", s, flags=re.I)
    s = re.sub(r"(\s(?:href|src)\s*=\s*)([\"'])\s*javascript:[\s\S]*?\2", r"\1\2\2", s, flags=re.I)
    s = re.sub(r"<\s*/?\s*(?:iframe|object|embed|link|meta|base|form|input)\b[^>]*>", "", s, flags=re.I)
    return s


def build_browser_html(html):
    return ("<!DOCTYPE html><html><head><meta charset=\"utf-8\"><style>"
            + _BROWSER_CSS + "</style></head><body>" + sanitize(html)
            + "<script>" + _ACCORDION_JS + "</script></body></html>")
