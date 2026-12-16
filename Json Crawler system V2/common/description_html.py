"""商品描述的统一清洗规则，阶段二落盘及原始商品解析共用。"""
import re
from html import escape
from html.parser import HTMLParser
from common.description_policy import strip_description_policy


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


class _TableRefCleaner(HTMLParser):
    """二次清理：删掉指向已删除表格的句子，以及内容只剩尺码表标题的元素。"""

    block_tags = {'p', 'div', 'li', 'td', 'th', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}

    def __init__(self):
        """初始化表格引用清理器，分别缓存根层和未闭合元素的内容。"""
        super().__init__(convert_charrefs=False)
        self.parts = []
        self.frames = []

    def _target(self):
        """返回当前元素的输出缓冲区，未进入元素时返回根缓冲区。"""
        return self.frames[-1]['parts'] if self.frames else self.parts

    def _flush(self, frame):
        """丢弃直接文本仅含尺码表标题的块，将其他片段合并到上层。"""
        text = re.sub(r'\s+', ' ', ''.join(frame['text'])).strip()
        if frame['tag'] in self.block_tags and text and SIZE_HEADING_PATTERN.match(text):
            return
        self._target().extend(frame['parts'])

    @staticmethod
    def _render_attrs(attrs):
        """转义有值的属性并拼接为 HTML 属性字符串。"""
        pieces = []
        for name, value in attrs:
            if value is None:
                continue
            pieces.append(f' {name}="{escape(value, quote=True)}"')
        return ''.join(pieces)

    def handle_starttag(self, tag, attrs):
        """直接输出无需闭合的标签，为其他元素暂存内容以便识别孤立标题。"""
        if tag in ('br', 'hr', 'wbr'):
            self._target().append(f'<{tag}>')
            return
        if tag in ('img', 'source', 'track', 'embed', 'param', 'meta', 'link', 'base', 'input'):
            self._target().append(f'<{tag}{self._render_attrs(attrs)}>')
            return
        self.frames.append({'tag': tag, 'parts': [f'<{tag}{self._render_attrs(attrs)}>'], 'text': []})

    def handle_startendtag(self, tag, attrs):
        """将自闭合标签及其转义后的属性写入当前缓冲区。"""
        self._target().append(f'<{tag}{self._render_attrs(attrs)}>')

    def handle_endtag(self, tag):
        """从内向外处理到最近的同名元素，保留没有对应起始标签的结束标签。"""
        index = None
        for position in range(len(self.frames) - 1, -1, -1):
            if self.frames[position]['tag'] == tag:
                index = position
                break
        if index is None:
            self._target().append(f'</{tag}>')
            return
        while len(self.frames) > index:
            frame = self.frames.pop()
            if frame['tag'] == tag:
                frame['parts'].append(f'</{tag}>')
            self._flush(frame)

    def handle_data(self, data):
        """移除表格引用句，再将保留的文字用于输出和尺码标题判断。"""
        data = _drop_table_refs(data)
        if not data:
            return
        self._target().append(data)
        if self.frames:
            self.frames[-1]['text'].append(data)

    def get_html(self):
        """处理尚未闭合的元素，返回清除表格引用后的 HTML。"""
        while self.frames:
            self._flush(self.frames.pop())
        return ''.join(self.parts).strip()


def strip_table_references(html):
    """清理删表后留下的引用句和孤立尺码表标题，返回整理后的 HTML。"""
    cleaner = _TableRefCleaner()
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

    __slots__ = ('tag', 'parts', 'text', 'closed', 'has_payload')

    def __init__(self, tag):
        """为单个元素初始化输出片段、子树文本、闭合标志和有效内容标志。"""
        self.tag = tag
        self.parts = []
        self.text = []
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
        if not frame.has_payload:
            if is_table_cell:
                self._append_empty_frame(frame)
            return
        self._current_parts().extend(frame.parts)
        if self.frames:
            self.frames[-1].has_payload = True
        text = self._current_text()
        if text is not None:
            text.extend(frame.text)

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
        if tag not in self.removed_content_tags | self.removed_void_tags:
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

def clean_body_html(body_html, *, keep_images=False, keep_tables=False):
    """清理商品描述中的店铺文案、货号、链接及多媒体，返回可用于商品详情的 HTML。

    默认删除图片和表格。开启保留后，图片只保留 src，表格保留行列结构。实际删表后才清理悬空引用。
    """
    if not body_html:
        return ''
    # 邮箱/外站链接在 a 标签被基础清洗丢弃前，先删除其所在整段，避免留下客服残句。
    prepared = strip_description_policy(str(body_html))
    parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
    parser.feed(prepared)
    parser.close()
    html = parser.get_html()
    if parser.removed_tables:
        without_refs = strip_table_references(html)
        if without_refs != html:
            parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
            parser.feed(without_refs)
            parser.close()
            html = parser.get_html()
    without_policy = strip_description_policy(html, clear_policy_only=False)
    if without_policy != html:
        parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
        parser.feed(without_policy)
        parser.close()
        return strip_description_policy(parser.get_html(), clear_policy_only=False)
    return html
