"""把描述 HTML 中的可见文本统一转成单个无序列表。

按块级元素边界提取文本，每条文本做成一个 <li>，整段包成 <ul>。
行内标签的文本并入所在块，<br> 视为分隔符，实体还原后重新转义。
本模块与 Utils/Html To UL/html_to_ul.py 的转换规则保持一致。
"""

import html
import re
from html.parser import HTMLParser

# 块级标签：遇到开始或结束标签时切分一条文本。
# 标题(h1~h6)、列表项(li)、段落(p)、容器(div/section...)各自成条；
# 表格单元格也按单元格切分，保证表格里的文字不丢。
BLOCK_TAGS = frozenset({
    'p', 'div', 'li', 'ul', 'ol', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'section', 'article', 'header', 'footer', 'main', 'aside', 'figure',
    'figcaption', 'dl', 'dt', 'dd', 'details', 'summary', 'blockquote',
    'table', 'tr', 'td', 'th', 'thead', 'tbody', 'tfoot', 'colgroup',
    'caption', 'hr', 'br', 'address', 'pre', 'form', 'fieldset',
    'legend', 'nav', 'center',
})

# 跳过整棵子树的内容（脚本/样式不是可见文本）。
SKIP_TAGS = frozenset({'script', 'style'})


class _TextToUl(HTMLParser):
    """按块级边界收集可见文本，输出 <ul><li>...</li></ul>。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []
        self._buf = []
        self._skip = 0

    def _flush(self):
        """把当前缓冲规范化为一条文本并转义；空文本跳过。"""
        text = ''.join(self._buf)
        self._buf = []
        text = re.sub(r'\s+', ' ', text).strip()
        if text:
            self.items.append(html.escape(text, quote=False))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self._skip += 1
            return
        if self._skip:
            return
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_startendtag(self, tag, attrs):
        """自闭合标签（如 <br/>）：同样在块级边界切分一次。"""
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
            return
        if self._skip:
            return
        if tag in BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if self._skip:
            return
        self._buf.append(data)

    def result(self, pretty=False):
        """返回无序列表文本；没有可见文本时返回空字符串。"""
        self._flush()
        if not self.items:
            return ''
        if pretty:
            body = '\n'.join(f'  <li>{item}</li>' for item in self.items)
            return f'<ul>\n{body}\n</ul>'
        return '<ul>' + ''.join(f'<li>{item}</li>' for item in self.items) + '</ul>'


def html_to_ul(source, pretty=False):
    """把一段 HTML 转成统一无序列表；无可见文本时返回空字符串。"""
    if not source:
        return ''
    parser = _TextToUl()
    try:
        parser.feed(str(source))
        parser.close()
    except Exception:
        # HTMLParser 已尽量容错，此处兜底返回已收集到的文本。
        pass
    return parser.result(pretty=pretty)
