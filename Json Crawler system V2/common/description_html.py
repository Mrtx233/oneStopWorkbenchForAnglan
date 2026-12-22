"""商品描述的统一清洗规则，阶段二落盘及原始商品解析共用。"""
import re
from html import escape
from html.parser import HTMLParser

from common.description_ul import html_to_ul


EMOJI_PATTERN = re.compile(
    # 键帽表情整体删除，避免 1️⃣ / #️⃣ / *️⃣ 清理后留下普通数字或符号。
    r'[0-9#*]\ufe0f?\u20e3'
    r'|['
    # BMP 内的表情字符：版权、商标、感叹/问号、信息标记。
    r'\u00a9\u00ae\u203c\u2049\u2122\u2139'
    # 表情箭头、时钟、键盘、播放控制及几何图标。
    r'\u2194-\u2199\u21a9-\u21aa\u231a-\u231b\u2328\u23cf'
    r'\u23e9-\u23f3\u23f8-\u23fa\u24c2\u25aa-\u25ab\u25b6\u25c0\u25fb-\u25fe'
    # 天气、手势、星座、棋子、爱心、宗教、工具、警告及交通等表情。
    r'\u2600-\u2604\u260e\u2611\u2614-\u2615\u2618\u261d'
    r'\u2620\u2622-\u2623\u2626\u262a\u262e-\u262f\u2638-\u263a'
    r'\u2640\u2642\u2648-\u2653\u265f-\u2660\u2663\u2665-\u2666\u2668'
    r'\u267b\u267e-\u267f\u2692-\u2697\u2699\u269b-\u269c\u26a0-\u26a1\u26a7'
    r'\u26aa-\u26ab\u26b0-\u26b1\u26bd-\u26be\u26c4-\u26c5\u26c8\u26ce-\u26cf'
    r'\u26d1\u26d3-\u26d4\u26e9-\u26ea\u26f0-\u26f5\u26f7-\u26fa\u26fd'
    # 剪刀、勾叉、闪光、雪花、爱心、装饰箭头、星星等表情。
    r'\u2702\u2705\u2708-\u270d\u270f\u2712\u2714\u2716\u271d\u2721\u2728'
    r'\u2733-\u2734\u2744\u2747\u274c\u274e\u2753-\u2755\u2757\u2763-\u2764'
    r'\u2795-\u2797\u27a1\u27b0\u27bf\u2934-\u2935\u2b05-\u2b07'
    r'\u2b1b-\u2b1c\u2b50\u2b55\u3030\u303d\u3297\u3299'
    # 清除组合表情的零宽连接符、键帽标记及文本/表情样式选择符。
    r'\u200d\u20e3\ufe0e\ufe0f'
    # 延续原有非 BMP 字符过滤，涵盖人脸、肤色、旗帜等补充平面表情。
    r'\U00010000-\U0010ffff'
    r']'
)


MADE_HEAD_PATTERN = re.compile(r'^[\W_]*made\s+in\b', re.IGNORECASE)
SKU_PATTERN = re.compile(r'(?<![a-z])sku(?![a-z])', re.IGNORECASE)
REMOVED_TEXT_PATTERNS = (MADE_HEAD_PATTERN, SKU_PATTERN)

MADE_SENTENCE_PATTERN = re.compile(
    r'(?:^|(?<=[.!?]))[ \t]*made\s+in\b[^.!?\n]*[.!?]?',
    re.IGNORECASE,
)


TABLE_REF_PATTERN = re.compile(
    r'\b(?:size\s+)?(?:table|chart)\s+(?:below|above)\b'
    r'|\bsee\s+(?:the\s+)?(?:size\s+)?(?:table|chart)\b'
    r'|\brefer\s+to\s+(?:the\s+)?(?:size\s+)?(?:table|chart)\b'
    r'|见下(?:表|图|方表格)|如下表',
    re.IGNORECASE,
)
SIZE_HEADING_PATTERN = re.compile(
    r'^(?:(?:size|sizing)\s*(?:guide|chart|table)|measurements?(?:\s*(?:guide|chart|table))?'
    r'|尺码(?:表|对照表|指南|说明)?|尺寸(?:表|对照表)?)[:：]?$',
    re.IGNORECASE,
)

# 尺码表标题的主体：size/sizing chart、size guide、size table、measurement(s) guide/table/chart，
# 以及中文「尺码表 / 尺码对照表 / 尺码指南 / 尺码说明 / 尺寸表 / 尺寸对照表」。
_SZ_CORE = (
    r'(?:size|sizing)\s*(?:guide|chart|table)'
    r'|measurements?(?:\s*(?:guide|chart|table))?'
    r'|尺码(?:表|对照表|指南|说明)?'
    r'|尺寸(?:表|对照表)?'
)
# 标题主体后面允许的说明后缀，任一可选、可组合：括号单位 (cm)/(inch)/(cm/inch)、
# as a reference / for reference / reference、& fit / and fit / fit。
_SZ_UNIT = r'(?:[（(][^）)]*[）)])'
_SZ_REF = r'(?:as\s+a\s+reference|for\s+reference|reference)'
_SZ_FIT = r'(?:(?:&|and)[ \t]*)?fit'
_SZ_SEP = r'[ \t]*'
_SIZE_HEADING_SUFFIX = (
    r'(?:' + _SZ_SEP + _SZ_UNIT + r')?'
    + r'(?:' + _SZ_SEP + _SZ_REF + r')?'
    + r'(?:' + _SZ_SEP + _SZ_FIT + r')?'
)
# 完整标题：整块文本从头到尾就是尺码表标题（可带冒号/句号），命中后整块删除。
SIZE_HEADING_FULL_PATTERN = re.compile(
    r'^(?:' + _SZ_CORE + r')[ \t]*' + _SIZE_HEADING_SUFFIX + r'[:：.。]?[ \t]*$',
    re.IGNORECASE,
)
# 标题前缀：以尺码表标题开头、后接冒号/横线及后续说明文字，命中后剥离前缀。
SIZE_HEADING_PREFIX_PATTERN = re.compile(
    r'^(?:' + _SZ_CORE + r')[ \t]*' + _SIZE_HEADING_SUFFIX + r'[ \t]*(?:[:：\-–—]|$)[ \t]*',
    re.IGNORECASE,
)


def _normalize_heading_text(text):
    """归一化用于标题判定的文本：还原常见空白实体、去零宽字符、压缩连续空白并去首尾空格。"""
    if not text:
        return ''
    text = text.replace('&nbsp;', ' ').replace('\u00a0', ' ')
    text = text.replace('\u200b', '').replace('\u200c', '').replace('\u200d', '')
    text = re.sub(r'\s+', ' ', text).strip()
    return text


def _clean_heading_text(text):
    """判断一段文本是否为孤立尺码表标题或标题前缀。

    返回 None 表示整段应删除；返回剩余文本表示剥掉标题前缀后保留的正文；
    返回原文本表示无需处理。
    """
    normalized = _normalize_heading_text(text)
    if not normalized:
        return text
    if SIZE_HEADING_FULL_PATTERN.match(normalized):
        return None
    stripped = SIZE_HEADING_PREFIX_PATTERN.sub('', normalized, count=1)
    if stripped != normalized:
        return stripped
    return text


def _drop_table_refs(text):
    """按句过滤指向表格或尺码图的提示，拼回其余句子。"""
    if not text:
        return text
    lowered = text.casefold()
    if not any(token in lowered for token in ('table', 'chart', '下表', '见下')):
        return text
    sentences = re.findall(r'[^.!?\n]*(?:[.!?]+|$)', text)
    kept = [sent for sent in sentences if not TABLE_REF_PATTERN.search(sent)]
    return ''.join(kept)


class _Node:
    """二次清理用的轻量节点：按文档顺序缓存文本与子节点，便于整棵子树判断。"""

    __slots__ = ('tag', 'attrs', 'content', 'void', 'startend')

    def __init__(self, tag, attrs=None, *, void=False, startend=False):
        self.tag = tag
        self.attrs = attrs or []
        self.content = []  # 字符串与子节点混排，保持原始文档顺序
        self.void = void
        self.startend = startend

    def append_text(self, data):
        """追加文本节点，相邻文本合并为一段。"""
        if not data:
            return
        if self.content and isinstance(self.content[-1], str):
            self.content[-1] += data
        else:
            self.content.append(data)

    def raw_text(self):
        """按文档顺序递归拼接子树原始文本（不做空白归一化）。"""
        parts = []
        for item in self.content:
            parts.append(item if isinstance(item, str) else item.raw_text())
        return ''.join(parts)

    def text_content(self):
        """递归拼接整棵子树的文本（含子节点），用于标题判定。"""
        return _normalize_heading_text(self.raw_text())

    def has_visual(self):
        """子树里是否还有图片这类视觉内容；用于标题清理时避免把图删成空标题。"""
        if self.tag == 'img':
            return True
        return any(not isinstance(item, str) and item.has_visual() for item in self.content)



class _TableRefCleaner(HTMLParser):
    """二次清理：删掉指向已删除表格的句子，以及内容只剩尺码表标题的元素。

    采用先建树、后判定的两段式：每个节点都能拿到完整子树文本，
    从而正确处理 <p><strong>Size Chart:</strong></p> 这类嵌套行内标签，
    也能对根层裸文本按行判定尺码表标题。
    """

    block_tags = {'p', 'div', 'li', 'td', 'th', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
    # 不承载正文的行内元素：其文本只参与父级的标题判定，自身不单独判标题。
    inline_tags = {'strong', 'b', 'span', 'font', 'em', 'i', 'u', 'small', 'big', 's', 'strike'}
    # 判定标题时直接看其文本的元素（块级元素与带视觉内容的容器）。
    heading_scope_tags = block_tags | {'section', 'article', 'header', 'footer', 'figcaption', 'figure'}

    def __init__(self, *, drop_refs=True, drop_headings=True):
        super().__init__(convert_charrefs=False)
        self.drop_refs = drop_refs
        self.drop_headings = drop_headings
        self.root = _Node('#root')
        self.stack = [self.root]

    def _top(self):
        return self.stack[-1]

    @staticmethod
    def _render_attrs(attrs):
        pieces = []
        for name, value in attrs:
            if value is None:
                continue
            pieces.append(f' {name}="{escape(value, quote=True)}"')
        return ''.join(pieces)

    def handle_starttag(self, tag, attrs):
        parent = self._top()
        if tag in ('br', 'hr', 'wbr'):
            parent.content.append(_Node(tag, attrs, void=True))
            return
        if tag in ('img', 'source', 'track', 'embed', 'param', 'meta', 'link', 'base', 'input'):
            parent.content.append(_Node(tag, attrs, void=True))
            return
        node = _Node(tag, attrs)
        parent.content.append(node)
        self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self._top().content.append(_Node(tag, attrs, void=True, startend=True))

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
        self._top().append_text(data)

    # ---- 输出序列化 ----
    def _render_open(self, node):
        if node.startend:
            return f'<{node.tag}{self._render_attrs(node.attrs)}>'
        return f'<{node.tag}{self._render_attrs(node.attrs)}>'

    def _emit(self, node, out):
        """递归输出节点：块级节点先判标题，命中则整棵丢弃；内联/空元素原样输出。"""
        if node.void:
            if node.tag == 'br':
                out.append('<br>')
            elif node.tag == 'hr':
                out.append('<hr>')
            elif node.tag == 'wbr':
                out.append('<wbr>')
            elif node.tag == 'img':
                out.append(f'<img{self._render_attrs(node.attrs)}>')
            else:
                out.append(self._render_open(node))
            return

        if node.tag == '#root':
            # 根层裸文本按行判定尺码表标题：整行命中删除，行首是标题前缀则剥前缀。
            for item in node.content:
                if isinstance(item, str):
                    text = item
                    if text and self.drop_headings:
                        kept_lines = []
                        for line in text.splitlines():
                            cleaned = _clean_heading_text(line)
                            if cleaned is None:
                                continue
                            kept_lines.append(cleaned)
                        text = '\n'.join(kept_lines)
                    out.append(text)
                else:
                    self._emit(item, out)
            return

        is_scope = node.tag in self.heading_scope_tags
        if self.drop_headings and is_scope:
            content = node.text_content()
            cleaned = _clean_heading_text(content)
            if cleaned is None:
                return
            if cleaned != content:
                node.content = [cleaned]

        out.append(self._render_open(node))
        for item in node.content:
            if isinstance(item, str):
                out.append(item)
            else:
                self._emit(item, out)
        out.append(f'</{node.tag}>')

    def get_html(self):
        out = []
        for item in self.root.content:
            if isinstance(item, str):
                out.append(item)
            else:
                self._emit(item, out)
        return ''.join(out).strip()


def strip_table_references(html, *, drop_refs=True, drop_headings=True):
    """清理删表后留下的引用句和孤立尺码表标题，返回整理后的 HTML。

    drop_refs 为 False 时不删指向表格/尺码图的句子，只删孤立标题；
    drop_headings 为 False 时只删指向句、不删标题（用于保留表格时避免误删表的标签）。
    """
    cleaner = _TableRefCleaner(drop_refs=drop_refs, drop_headings=drop_headings)
    cleaner.feed(html)
    cleaner.close()
    return cleaner.get_html()


def strip_made_sentences(text):
    """删除以 Made in 开头的句子并整理空白，保留出现在句中的产地描述。"""
    if 'made' not in text.casefold():
        return text
    cleaned = MADE_SENTENCE_PATTERN.sub('', text)
    if cleaned == text:
        return text
    if MADE_SENTENCE_PATTERN.match(text):
        cleaned = cleaned.lstrip(' \t')
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned)
    return cleaned if cleaned.strip() else ''


class _Element:
    """未闭合元素：自己收集输出片段与子树文本，闭合时再决定保留还是丢弃。"""

    __slots__ = ('tag', 'parts', 'text', 'direct_text', 'closed', 'has_payload')

    def __init__(self, tag):
        """为单个元素初始化输出片段、子树文本、闭合标志和有效内容标志。"""
        self.tag = tag
        self.parts = []
        self.text = []        # 子树文本（含子元素文本），用于整块判定（SKU / made in）
        self.direct_text = []  # 仅自身直接承载的文本，用于解包判断
        self.closed = False
        self.has_payload = False


class CleanBodyHtmlParser(HTMLParser):
    removed_content_tags = {
        'a', 'video', 'iframe', 'object', 'script', 'style', 'template', 'noscript', 'svg', 'table',
    }
    removed_void_tags = {
        'img', 'source', 'track', 'embed', 'param',
        'meta', 'link', 'base', 'input', 'area', 'col',
    }
    void_tags = {
        'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
        'link', 'meta', 'param', 'source', 'track', 'wbr',
    }
    image_attrs = {'src'}
    table_structure_tags = {'table', 'colgroup', 'thead', 'tbody', 'tfoot', 'tr'}
    # 无语义的包裹容器：自身不直接承载文本时，解包后把子元素提升到父层，
    # 用于消除 <div><div>... 这类冗余嵌套。
    unwrap_tags = {'div', 'section', 'article', 'header', 'footer', 'main', 'aside', 'figure'}
    # 行内无语义标签：清洗后属性已全部去除，标签本身失去意义，无条件解包只留文本。
    inline_unwrap_tags = {
        'span', 'font', 'b', 'strong', 'em', 'i', 'u', 's', 'strike',
        'small', 'big', 'sub', 'sup', 'abbr', 'label', 'mark',
    }
    # 内含 <br> 时拆成 <ul><li> 列表的块级容器（li/td/th 内的 <br> 不拆，避免非法嵌套）。
    br_list_tags = {'p', 'div'}

    def __init__(self, *, keep_images=False, keep_tables=False):
        """根据图片与表格保留选项配置解析器，初始化元素栈、跳过栈和表格计数。"""
        super().__init__(convert_charrefs=True)
        self.keep_images = bool(keep_images)
        self.keep_tables = bool(keep_tables)
        self.removed_content_tags = set(self.removed_content_tags)
        if self.keep_tables:
            self.removed_content_tags.discard('table')
        self.parts = []
        self.frames = []
        self.skip_stack = []
        self.removed_tables = 0
        self.removed_images = 0
        self.table_depth = 0

    @staticmethod
    def _render_attrs(attrs):
        """仅输出表格的 colspan、rowspan 和 span 属性，并转义属性值。"""
        pieces = []
        for name, value in attrs:
            if name in ('colspan', 'rowspan', 'span') and value is not None:
                pieces.append(f' {name}="{escape(value, quote=True)}"')
        return ''.join(pieces)

    def _current_parts(self):
        """返回最内层元素的 HTML 缓冲区，栈为空时返回根层缓冲区。"""
        return self.frames[-1].parts if self.frames else self.parts

    def _current_text(self):
        """返回当前元素的子树文本缓冲区，位于根层时返回 None。"""
        return self.frames[-1].text if self.frames else None

    @staticmethod
    def _normalize_text_data(data):
        """移除纯空白节点和排版缩进，压缩连续空白，尽量保留正文边界的单个空格。"""
        if not data or not data.strip():
            return ''
        if any(char in data for char in ('\r', '\n', '\t')):
            return re.sub(r'\s+', ' ', data).strip()
        normalized = re.sub(r'[^\S\r\n\t]+', ' ', data)
        if re.match(r'^[ ]{2,}', data):
            normalized = normalized.lstrip(' ')
        if re.search(r'[ ]{2,}$', data):
            normalized = normalized.rstrip(' ')
        return normalized

    def _append_empty_frame(self, frame):
        """保留空单元格的标签以维持列位置，仅在原文显式闭合时写出结束标签。"""
        self._current_parts().extend(frame.parts[:1])
        if frame.closed:
            self._current_parts().append(f'</{frame.tag}>')

    def _absorb(self, frame):
        """把保留的子元素片段和文字合并到父层，过滤空元素时保留表格结构和单元格位置。"""
        is_table_structure = frame.tag in self.table_structure_tags
        is_table_cell = self.table_depth > 0 and frame.tag in {'td', 'th'}
        if is_table_structure:
            self._current_parts().extend(frame.parts)
            if self.frames:
                self.frames[-1].has_payload = True
            text = self._current_text()
            if text is not None:
                text.extend(frame.text)
            return
        if self._should_drop(frame):
            if is_table_cell:
                self._append_empty_frame(frame)
            return
        # 行内无语义标签无条件解包：丢弃标签，只保留标签内文本与子元素内容。
        if frame.tag in self.inline_unwrap_tags:
            inner = frame.parts[1:-1] if frame.closed else frame.parts[1:]
            self._current_parts().extend(inner)
            if self.frames:
                self.frames[-1].has_payload = True
            text = self._current_text()
            if text is not None:
                text.extend(frame.text)
            return
        if not frame.has_payload:
            if is_table_cell:
                self._append_empty_frame(frame)
            return
        # 解包无语义容器：自身无直接文本时，丢弃自身标签、仅提升子元素内容。
        if frame.tag in self.unwrap_tags and not self._has_direct_text(frame):
            self._current_parts().extend(frame.parts[1:-1] if frame.closed else frame.parts[1:])
            if self.frames:
                self.frames[-1].has_payload = True
            text = self._current_text()
            if text is not None:
                text.extend(frame.text)
            return
        # 块级元素内含 <br> 时，按 <br> 拆成 <ul><li> 列表。
        # 仅 p/div 这类段落容器转换；li/td/th 等列表项与单元格内的 <br> 保留原样，
        # 避免生成 <ul><ul> 或 <li> 内嵌列表的非法结构。
        inner = frame.parts[1:-1] if frame.closed else frame.parts[1:]
        if frame.tag in self.br_list_tags and any(part == '<br>' for part in inner):
            self._current_parts().extend(self._br_to_list(inner))
            if self.frames:
                self.frames[-1].has_payload = True
            text = self._current_text()
            if text is not None:
                text.extend(frame.text)
            return
        self._current_parts().extend(frame.parts)
        if self.frames:
            self.frames[-1].has_payload = True
        text = self._current_text()
        if text is not None:
            text.extend(frame.text)

    @staticmethod
    def _br_to_list(inner):
        """把含 <br> 的内容片段按 <br> 切分成 <ul><li> 列表。

        inner 是元素标签之间的 parts 列表（字符串与子标签混合），其中 <br>
        以独立的 '<br>' 字符串出现。按 <br> 切分后，每个非空分段包成 <li>。
        """
        segments = [[]]
        for part in inner:
            if part == '<br>':
                segments.append([])
            else:
                segments[-1].append(part)
        items = []
        for seg in segments:
            text = ''.join(seg).strip()
            if text:
                items.append(f'<li>{text}</li>')
        return [f'<ul>{"".join(items)}</ul>'] if items else []

    @staticmethod
    def _has_direct_text(frame):
        """判断元素自身是否直接承载了非空白文本（区别于后代元素里的文本）。

        纯包裹容器（如 <div><p>...</p></div>）自身不含直接文本，只有子元素里
        才有文字，此时可安全解包；而 <div>标题</div> 这类直接含文本的容器不能解包。
        """
        return bool(frame.direct_text) and any(part.strip() for part in frame.direct_text)

    @staticmethod
    def _matches_text(text):
        """判断一行裸文本是否以产地声明开头或包含独立的 SKU 标识。"""
        if not text:
            return False
        text = re.sub(r'\s+', ' ', text).strip()
        return bool(text) and any(pattern.search(text) for pattern in REMOVED_TEXT_PATTERNS)

    @classmethod
    def _should_drop(cls, frame):
        """检查元素子树是否含 SKU 标识，或是否仅由应删除的产地声明组成。"""
        if not frame.text:
            return False
        text = re.sub(r'\s+', ' ', ' '.join(frame.text)).strip()
        if not text:
            return False
        if SKU_PATTERN.search(text):
            return True
        return bool(MADE_HEAD_PATTERN.search(text)) and not strip_made_sentences(text).strip()

    def handle_starttag(self, tag, attrs):
        """按标签类型跳过整棵子树、直接输出空元素或缓存普通元素，并跟踪表格深度。"""
        if tag in self.removed_content_tags:
            if tag == 'table':
                self.removed_tables += 1
            self.skip_stack.append(tag)
            return
        if tag == 'img' and self.keep_images:
            if not self.skip_stack:
                # 图片仅保留 src；不将懒加载属性转换为 src。
                attributes = ''.join(f' {name}="{escape(value, quote=True)}"'
                                     for name, value in attrs
                                     if name in self.image_attrs and value is not None)
                self._current_parts().append(f'<img{attributes}>')
                if self.frames:
                    self.frames[-1].has_payload = True
            return
        if self.skip_stack:
            return
        in_table = self.table_depth > 0
        if tag == 'table':
            self.table_depth += 1
            in_table = True
        if in_table:
            if tag in self.void_tags:
                self._current_parts().append(f'<{tag}{self._render_attrs(attrs)}>')
                return
            frame = _Element(tag)
            frame.parts.append(f'<{tag}{self._render_attrs(attrs)}>')
            self.frames.append(frame)
            return
        if tag in self.removed_void_tags:
            if tag == 'img':
                self.removed_images += 1
            return
        if tag in self.void_tags:
            self._current_parts().append(f'<{tag}>')
            return
        frame = _Element(tag)
        frame.parts.append(f'<{tag}>')
        self.frames.append(frame)

    def handle_endtag(self, tag):
        """结束对应的跳过区间或逐层合并已解析的元素，内层缺失的结束标签不补写。"""
        if tag in self.removed_content_tags:
            for index in range(len(self.skip_stack) - 1, -1, -1):
                if self.skip_stack[index] == tag:
                    del self.skip_stack[index:]
                    break
            return
        if self.skip_stack or tag in self.void_tags:
            return
        if tag == 'table' and self.table_depth > 0:
            self.table_depth -= 1
        index = None
        for position in range(len(self.frames) - 1, -1, -1):
            if self.frames[position].tag == tag:
                index = position
                break
        if index is None:
            self._current_parts().append(f'</{tag}>')
            return
        while len(self.frames) > index:
            frame = self.frames.pop()
            if frame.tag == tag:
                frame.parts.append(f'</{tag}>')
                frame.closed = True
            self._absorb(frame)

    def handle_startendtag(self, tag, attrs):
        """按图片和表格策略过滤自闭合标签，跳过被移除容器内的内容。"""
        if tag == 'img' and self.keep_images:
            self.handle_starttag(tag, attrs)
            return
        if self.skip_stack:
            return
        if self.table_depth > 0:
            self._current_parts().append(f'<{tag}{self._render_attrs(attrs)}>')
            return
        if tag in self.removed_void_tags:
            if tag == 'img':
                self.removed_images += 1
            return
        if tag not in self.removed_content_tags:
            self._current_parts().append(f'<{tag}>')

    def handle_data(self, data):
        """过滤表情和产地声明，规范空白并转义正文。根层裸文本按行过滤，元素内原文用于整块判断。"""
        if self.skip_stack:
            return
        data = EMOJI_PATTERN.sub('', data)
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
                data = '\n'.join(kept)
            normalized_lines = [self._normalize_text_data(line) for line in data.splitlines()]
            normalized_lines = [line for line in normalized_lines if line]
            if not normalized_lines:
                return
            data = '\n'.join(normalized_lines)
        else:
            data = self._normalize_text_data(data)
            if not data:
                return
        self._current_parts().append(escape(data, quote=False))
        if data.strip() and self.frames:
            self.frames[-1].has_payload = True

    def get_html(self):
        """从内向外合并剩余元素并返回清洗后的 HTML，不额外补写结束标签。"""
        while self.frames:
            self._absorb(self.frames.pop())
        return ''.join(self.parts).strip()

# 结构修复用的空元素：这些标签没有结束标签，闭合它们只会破坏 structure。
STRUCTURE_VOID_TAGS = frozenset({
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
    'link', 'meta', 'param', 'source', 'track', 'wbr',
})
# HTML 允许的省略结束标签：同名新标签开始时先自动闭合前一个，避免 <p><p> 这类非法嵌套。
STRUCTURE_AUTO_CLOSE_TAGS = frozenset({
    'p', 'li', 'dt', 'dd', 'td', 'th', 'tr', 'thead', 'tbody', 'tfoot', 'option',
})


def _render_start_tag(tag, attrs, self_closing=False):
    """把解析得到的标签与属性还原成字符串，属性值按引号规则转义。"""
    pieces = []
    for name, value in attrs:
        if value is None:
            pieces.append(f' {name}')
        else:
            pieces.append(f' {name}="{escape(value, quote=True)}"')
    inner = ''.join(pieces)
    return f'<{tag}{inner}/>' if self_closing else f'<{tag}{inner}>'


class _StructureRepair(HTMLParser):
    """用显式栈修复 HTML：补全缺失结束标签、丢弃多余结束标签、纠正交叉嵌套。

    只改标签结构，不动文本和实体；修复动作记录在 issues 中，便于审查与测试。
    """

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.parts = []
        self.stack = []
        self.issues = []

    def _close_top(self):
        """闭合栈顶标签并输出结束标签。"""
        tag = self.stack.pop()
        self.parts.append(f'</{tag}>')

    def _close_through(self, tag, *, note=True):
        """闭合到指定标签为止；指定标签不在栈中时返回 False。"""
        if tag not in self.stack:
            return False
        while self.stack and self.stack[-1] != tag:
            if note:
                self.issues.append(('crossed-open', self.stack[-1]))
            self._close_top()
        if self.stack:
            self._close_top()
        return True

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in STRUCTURE_AUTO_CLOSE_TAGS and tag in self.stack:
            self._close_through(tag, note=False)
        if tag in STRUCTURE_VOID_TAGS:
            self.parts.append(_render_start_tag(tag, attrs))
            return
        self.stack.append(tag)
        self.parts.append(_render_start_tag(tag, attrs))

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        self.parts.append(_render_start_tag(
            tag, attrs, self_closing=tag not in STRUCTURE_VOID_TAGS))

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in STRUCTURE_VOID_TAGS:
            self.issues.append(('void-end', tag))
            return
        if not self.stack:
            self.issues.append(('stray-end', tag))
            return
        if self.stack[-1] == tag:
            self._close_top()
            return
        if tag in self.stack:
            self.issues.append(('crossed-end', tag))
            self._close_through(tag)
        else:
            self.issues.append(('stray-end', tag))

    def handle_data(self, data):
        self.parts.append(data)

    def handle_entityref(self, name):
        self.parts.append(f'&{name};')

    def handle_charref(self, name):
        self.parts.append(f'&#{name};')

    def handle_comment(self, data):
        self.parts.append(f'<!--{data}-->')

    def handle_decl(self, decl):
        self.parts.append(f'<!{decl}>')

    def result(self):
        """补齐所有未闭合标签，返回结构合法的 HTML。"""
        while self.stack:
            self.issues.append(('unclosed', self.stack[-1]))
            self._close_top()
        return ''.join(self.parts)


def repair_html_structure(html):
    """严格修复 HTML 结构，保证标签成对且嵌套合法；解析异常时原样返回。"""
    if not html:
        return ''
    text = str(html)
    repair = _StructureRepair()
    try:
        repair.feed(text)
        repair.close()
        return repair.result()
    except Exception:
        return text


def audit_html_structure(html):
    """审查 HTML 结构，返回 (是否合法, 问题列表)；只读，不修改输入。"""
    checker = _StructureRepair()
    try:
        checker.feed(str(html or ''))
        checker.close()
        issues = list(checker.issues)
        issues.extend(('unclosed', tag) for tag in reversed(checker.stack))
        return (not issues), issues
    except Exception as exc:
        return False, [('parse-error', str(exc))]


# 判定 <br> 是否处于块边界时使用的块级标签集合。
_BR_BLOCK_TAGS = frozenset({
    'address', 'article', 'aside', 'blockquote', 'dd', 'div', 'dl', 'dt',
    'figcaption', 'figure', 'footer', 'form', 'h1', 'h2', 'h3', 'h4', 'h5',
    'h6', 'header', 'hr', 'li', 'main', 'nav', 'ol', 'p', 'pre', 'section',
    'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'ul',
})
# 这些空元素视为正文/视觉内容，<br> 相邻时不算多余。
_BR_CONTENT_VOID_TAGS = frozenset({'img', 'video', 'iframe', 'object', 'embed', 'hr'})


class _BrTokenParser(HTMLParser):
    """把 HTML 拆成保留原始写法的 token 流，供多余 <br> 清理使用。"""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.tokens = []

    def handle_starttag(self, tag, attrs):
        raw = self.get_starttag_text() or f'<{tag}>'
        self.tokens.append(('start', tag.lower(), raw))

    def handle_startendtag(self, tag, attrs):
        raw = self.get_starttag_text() or f'<{tag}/>'
        self.tokens.append(('start', tag.lower(), raw))

    def handle_endtag(self, tag):
        self.tokens.append(('end', tag.lower(), f'</{tag}>'))

    def handle_data(self, data):
        self.tokens.append(('data', data, data))

    def handle_entityref(self, name):
        raw = f'&{name};'
        self.tokens.append(('data', raw, raw))

    def handle_charref(self, name):
        raw = f'&#{name};'
        self.tokens.append(('data', raw, raw))

    def handle_comment(self, data):
        self.tokens.append(('other', '', f'<!--{data}-->'))

    def handle_decl(self, decl):
        self.tokens.append(('other', '', f'<!{decl}>'))


def _is_br_token(token):
    return token[0] == 'start' and token[1] == 'br'


def _br_side_has_content(tokens, index, step):
    """从 <br> 向指定方向查找同一块内是否还有正文或视觉内容。"""
    j = index + step
    while 0 <= j < len(tokens):
        kind, name, raw = tokens[j]
        if kind == 'data':
            if raw.strip():
                return True
            j += step
            continue
        if kind in ('start', 'end'):
            if name in _BR_BLOCK_TAGS:
                return False
            if kind == 'start' and name in _BR_CONTENT_VOID_TAGS:
                return True
            j += step
            continue
        j += step
    return False


def strip_redundant_br(html):
    """删除多余的 <br>：段首/段尾、块级标签边界处，以及连续重复的 <br>（只保留一个）。

    文字之间用于换行的 <br> 保留。文本、实体和标签原始写法保持不变；解析异常时原样返回。
    """
    if not html:
        return ''
    text = str(html)
    if '<br' not in text.lower():
        return text
    parser = _BrTokenParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        return text
    # 先合并连续 <br>（中间仅空白视为连续），只留一个。
    tokens = []
    for token in parser.tokens:
        if _is_br_token(token):
            prev = len(tokens) - 1
            while prev >= 0 and tokens[prev][0] == 'data' and not tokens[prev][2].strip():
                prev -= 1
            if prev >= 0 and _is_br_token(tokens[prev]):
                del tokens[prev + 1:]
                continue
        tokens.append(token)
    # 再删除处于段首/段尾或块级边界的 <br>。
    kept = []
    for i, token in enumerate(tokens):
        if _is_br_token(token):
            before = _br_side_has_content(tokens, i, -1)
            after = _br_side_has_content(tokens, i, 1)
            if not (before and after):
                continue
        kept.append(token[2])
    return ''.join(kept)


def clean_body_html(body_html, *, keep_images=False, keep_tables=False, to_ul=False):
    """清理商品描述并返回结构合法的 HTML。

    流程：① HTML 结构清洗（去标签、去属性、删表情、规范空白）
    → ② 表格引用清理 → ③ HTML 结构严格修复 → ④ 删除多余的 <br>
    → ⑤ 可选：把全部可见文本提取成单个无序列表（默认关闭）。
    图片、表格默认删除，开启后只保留指定属性。
    """
    if not body_html:
        return ''
    html = str(body_html)
    parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
    parser.feed(html)
    parser.close()
    html = parser.get_html()
    refs_dirty = parser.removed_tables > 0 or parser.removed_images > 0
    # 关闭表格保留（默认）时，即使源描述没有 <table>，也清理孤立的尺码表标题。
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
