"""商品描述的统一清洗规则，阶段二落盘及原始商品解析共用。"""
import re
from html import escape
from html.parser import HTMLParser
from common.description_policy import strip_description_policy


# 描述保留正常标点、币种及尺寸单位，只过滤表情和相关组合标记。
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


# 清理规则：元素子树文本命中任一条，就移除该元素；
# 不在任何元素内的裸文本命中则直接删除该行。
# - made in：只认元素开头（允许前置符号与空白），如 <li>• Made in Poland</li>；
#   句中的 “This dress is made in Italy” 属于正常描述，不删。
# - sku：前后不接字母，命中 SKU、SKU:123、SKU#1、SKU123，不命中 skus。
MADE_HEAD_PATTERN = re.compile(r'^[\W_]*made\s+in\b', re.IGNORECASE)
SKU_PATTERN = re.compile(r'(?<![a-z])sku(?![a-z])', re.IGNORECASE)
REMOVED_TEXT_PATTERNS = (MADE_HEAD_PATTERN, SKU_PATTERN)

# 句子级规则：以 made in 开头的一句整句删除，用于段尾的 “... Made in the USA with quality you can trust.”
# 句子起点限定为文本开头或 . ! ? 之后，避免误删 “This dress is made in Italy” 这类句中描述。
MADE_SENTENCE_PATTERN = re.compile(
    r'(?:^|(?<=[.!?]))[ \t]*made\s+in\b[^.!?\n]*[.!?]?',
    re.IGNORECASE,
)


# 表格被整段删除后，描述里指向它的句子与纯标题会变成悬空内容，这里一并清掉。
# 只在该条描述确实删过 table 时启用，避免误伤正文里的普通 “table / chart” 用词。
TABLE_REF_PATTERN = re.compile(
    r'\b(?:size\s+)?(?:table|chart)\s+(?:below|above)\b'
    r'|\bsee\s+(?:the\s+)?(?:size\s+)?(?:table|chart)\b'
    r'|\brefer\s+to\s+(?:the\s+)?(?:size\s+)?(?:table|chart)\b'
    r'|见下(?:表|图|方表格)|如下表',
    re.IGNORECASE,
)
# 尺码表标题的主体：size/sizing chart、size guide、size table、measurement(s) guide/table/chart，
# 以及中文「尺码表 / 尺码对照表 / 尺码指南 / 尺码说明 / 尺寸表 / 尺寸对照表」。
_SIZE_HEADING_CORE = (
    r'(?:size|sizing)\s*(?:guide|chart|table)'
    r'|measurements?(?:\s*(?:guide|chart|table))?'
    r'|尺码(?:表|对照表|指南|说明)?'
    r'|尺寸(?:表|对照表)?'
)
# 标题主体后面允许的说明后缀，任一可选、可组合：括号单位 (cm)/(inch)/(cm/inch)、
# as a reference / for reference / reference、& fit / and fit / fit。
_SZ_UNIT = r'(?:[（(][^）)]*[）)])'            # 括号单位，如 (cm) / (inch) / (cm/inch)
_SZ_REF = r'(?:as\s+a\s+reference|for\s+reference|reference)'
_SZ_FIT = r'(?:(?:&|and)[ \t]*)?fit'
_SZ_SEP = r'[ \t]*'
_SIZE_HEADING_SUFFIX = (
    r'(?:' + _SZ_SEP + _SZ_UNIT + r')?'       # 可选括号单位
    + r'(?:' + _SZ_SEP + _SZ_REF + r')?'      # 可选 reference 说明
    + r'(?:' + _SZ_SEP + _SZ_FIT + r')?'      # 可选 & fit / fit
)
# 完整标题：整块文本从头到尾就是尺码表标题（可带冒号/句号），命中后整块删除。
SIZE_HEADING_FULL_PATTERN = re.compile(
    r'^(?:' + _SIZE_HEADING_CORE + r')[ \t]*' + _SIZE_HEADING_SUFFIX + r'[:：.。]?[ \t]*$',
    re.IGNORECASE,
)
# 标题前缀：以尺码表标题开头、后接冒号/横线及后续说明文字（如 "Size Chart: Please refer..."），
# 命中后剥离前缀，剩余文字再按句过滤。
SIZE_HEADING_PREFIX_PATTERN = re.compile(
    r'^(?:' + _SIZE_HEADING_CORE + r')[ \t]*' + _SIZE_HEADING_SUFFIX + r'[ \t]*(?:[:：\-–—]|$)[ \t]*',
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

    返回 None 表示整段应删除；返回剩余文本表示剥掉标题前缀后保留的正文
    （可能为空字符串）；返回原文本表示无需处理。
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
    """删除指向表格的句子，保留同段其他句子与原有空白。"""
    if not text:
        return text
    lowered = text.casefold()
    if not any(token in lowered for token in ('table', 'chart', '下表', '见下')):
        return text
    sentences = re.findall(r'[^.!?\n]*(?:[.!?]+|$)', text)
    kept = [sent for sent in sentences if not TABLE_REF_PATTERN.search(sent)]
    return ''.join(kept)


class _Node:
    """二次清理用的轻量节点：缓存子节点、自身文本与属性，便于整棵子树判断。"""

    __slots__ = ('tag', 'attrs', 'children', 'text', 'void', 'startend')

    def __init__(self, tag, attrs=None, *, void=False, startend=False):
        self.tag = tag
        self.attrs = attrs or []
        self.children = []
        self.text = ''
        self.void = void
        self.startend = startend

    def text_content(self):
        """递归拼接整棵子树的文本（含子节点），用于标题判定。"""
        parts = [self.text]
        for child in self.children:
            parts.append(child.text_content())
        return _normalize_heading_text(''.join(parts))

    def has_visual(self):
        """子树里是否还有图片这类视觉内容；用于标题清理时避免把图删成空标题。"""
        if self.tag == 'img':
            return True
        return any(child.has_visual() for child in self.children)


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
            node = _Node(tag, attrs, void=True)
            parent.children.append(node)
            return
        if tag in ('img', 'source', 'track', 'embed', 'param', 'meta', 'link', 'base', 'input'):
            node = _Node(tag, attrs, void=True)
            parent.children.append(node)
            return
        node = _Node(tag, attrs)
        parent.children.append(node)
        self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _Node(tag, attrs, void=True, startend=True)
        self._top().children.append(node)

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
        self._top().text += data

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
            # 根层裸文本按行判定尺码表标题：整行命中删除，行首是标题前缀则剥前缀，
            # 其余文本原样保留（普通描述中的 size chart 用词不受影响）。
            if node.text and self.drop_headings:
                kept_lines = []
                for line in node.text.splitlines():
                    cleaned = _clean_heading_text(line)
                    if cleaned is None:
                        continue
                    kept_lines.append(cleaned)
                node.text = '\n'.join(kept_lines)
            out.append(node.text)
            for child in node.children:
                self._emit(child, out)
            return

        # 只有需要判标题的元素才走标题规则；内联标签始终透传，其文本已并入父级判断。
        is_scope = node.tag in self.heading_scope_tags
        if self.drop_headings and is_scope:
            content = node.text_content()
            cleaned = _clean_heading_text(content)
            if cleaned is None:
                return  # 孤立标题，整棵删除
            if cleaned != content:
                node.text = cleaned
                node.children = []  # 前缀剥离后丢弃其内联子标签，保留纯文本

        out.append(self._render_open(node))
        out.append(node.text)
        for child in node.children:
            self._emit(child, out)
        out.append(f'</{node.tag}>')

    def get_html(self):
        out = []
        for child in self.root.children:
            self._emit(child, out)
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
    """删除以 made in 开头的句子；只删句子，保留同段其余内容。"""
    if 'made' not in text.casefold():
        return text
    cleaned = MADE_SENTENCE_PATTERN.sub('', text)
    if cleaned == text:
        return text
    if MADE_SENTENCE_PATTERN.match(text):  # 句首命中时去掉遗留的前导空白
        cleaned = cleaned.lstrip(' \t')
    cleaned = re.sub(r'[ \t]{2,}', ' ', cleaned)
    return cleaned if cleaned.strip() else ''


class _Element:
    """未闭合元素：自己收集输出片段与子树文本，闭合时再决定保留还是丢弃。"""

    __slots__ = ('tag', 'parts', 'text', 'closed', 'has_payload')

    def __init__(self, tag):
        self.tag = tag
        self.parts = []      # 该元素产出的 HTML 片段（含子元素）
        self.text = []       # 该元素子树内的原始文本，供清空规则判定
        self.closed = False  # 是否在源码里显式闭合，决定清空后是否补结束标签
        self.has_payload = False  # 是否有真正保留的内容（文字或图片）


class CleanBodyHtmlParser(HTMLParser):
    # 媒体容器连同内部资源和兜底文字一起删除，避免留下播放器碎片。
    # script/style/template/noscript 是代码或不可见内容，留着会把 URL、id 选择器写进描述；
    # svg 与图片同属媒体资源，属性剥离后只剩空壳，默认一并删除；
    # table 多为尺码表 / 参数表，平台详情页不识别表格结构，且 cm 与 in 双语数值会把描述撑长，
    # 因此默认连标签带内容整段删除（含嵌套表格）；开启 keep_tables 时把 table 当作普通标签保留。
    removed_content_tags = {
        'a', 'video', 'iframe', 'object', 'script', 'style', 'template', 'noscript', 'svg', 'table',
    }
    # 没有正文意义的标签直接丢弃（meta/link/base/input 等出现在描述里只是残留）
    removed_void_tags = {
        'img', 'source', 'track', 'embed', 'param',
        'meta', 'link', 'base', 'input', 'area', 'col',
    }
    void_tags = {
        'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
        'link', 'meta', 'param', 'source', 'track', 'wbr',
    }
    image_attrs = {'src'}
    # 表格结构容器标签：只做结构、不承载正文，空内容时也不清理（保留 colgroup/thead/tbody/tr 等骨架）。
    table_structure_tags = {'table', 'colgroup', 'thead', 'tbody', 'tfoot', 'tr'}

    def __init__(self, *, keep_images=False, keep_tables=False):
        super().__init__(convert_charrefs=True)
        self.keep_images = bool(keep_images)
        self.keep_tables = bool(keep_tables)
        # keep_tables 开启时把 table 从「整段删除」名单里摘出，当作普通标签走常规保留流程。
        self.removed_content_tags = set(self.removed_content_tags)
        if self.keep_tables:
            self.removed_content_tags.discard('table')
        self.parts = []       # 根层输出
        self.frames = []      # 未闭合元素栈：闭合时才知道子树文本是否命中删除规则
        self.skip_stack = []
        self.removed_tables = 0  # 删掉的 table 数量，供二次清理判断是否需要删悬空引用
        self.removed_images = 0  # 删掉的 img 数量，供二次清理判断是否清理只剩标题的图片占位
        self.table_depth = 0     # 当前处于 table 子树内的嵌套层数，>0 时标签保留原始属性

    @staticmethod
    def _render_attrs(attrs):
        # 只保留行列合并相关的属性（colspan/rowspan/span），其余 style/class/width 等一律丢弃，
        # 让表格保持干净的合并结构而不带冗余 CSS。span 是 col 的列数定义属性，
        # 保留后 <col span="4"> 才能如实表达 colgroup 的列数。
        pieces = []
        for name, value in attrs:
            if name in ('colspan', 'rowspan', 'span') and value is not None:
                pieces.append(f' {name}="{escape(value, quote=True)}"')
        return ''.join(pieces)

    # ---- 缓冲区 ----
    def _current_parts(self):
        # 输出写到最内层未闭合元素；没有未闭合元素时写根层
        return self.frames[-1].parts if self.frames else self.parts

    def _current_text(self):
        # 子树文本先只累积到最内层，闭合后由 _absorb 上抛给祖先
        return self.frames[-1].text if self.frames else None

    @staticmethod
    def _normalize_text_data(data):
        # 商品描述常以 pretty-print HTML 保存：标签之间及标签内部会有大量换行、Tab 和缩进。
        # 纯空白节点直接丢弃；含换行/Tab 的格式化空白压成一个普通空格并去掉两端缩进。
        if not data or not data.strip():
            return ''
        if any(char in data for char in ('\r', '\n', '\t')):
            return re.sub(r'\s+', ' ', data).strip()
        # 普通单个空格可能是标签间的有效语义空格，保留它；连续空格按排版缩进压成一个。
        normalized = re.sub(r'[^\S\r\n\t]+', ' ', data)
        if re.match(r'^[ ]{2,}', data):
            normalized = normalized.lstrip(' ')
        if re.search(r'[ ]{2,}$', data):
            normalized = normalized.rstrip(' ')
        return normalized

    def _append_empty_frame(self, frame):
        # 表格单元格即使无内容也要保留，避免改变列位置。
        self._current_parts().extend(frame.parts[:1])
        if frame.closed:
            self._current_parts().append(f'</{frame.tag}>')

    def _absorb(self, frame):
        # 表格结构容器无正文也保留；普通空标签与被文字规则清空的标签整体移除。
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
        if not text:
            return False
        # 片段之间补空格再合并空白，避免 <b>made</b><i>in</i> 被粘成 madein
        text = re.sub(r'\s+', ' ', text).strip()
        return bool(text) and any(pattern.search(text) for pattern in REMOVED_TEXT_PATTERNS)

    @classmethod
    def _should_drop(cls, frame):
        # 命中即移除整个元素；判据都用元素原文，避免被句子级删除影响
        if not frame.text:
            return False
        text = re.sub(r'\s+', ' ', ' '.join(frame.text)).strip()
        if not text:
            return False
        if SKU_PATTERN.search(text):
            return True
        # made in 只在整个元素就是这一句时清空，避免连带删掉同段其他句子
        return bool(MADE_HEAD_PATTERN.search(text)) and not strip_made_sentences(text).strip()

    # ---- 解析回调 ----
    def handle_starttag(self, tag, attrs):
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
        # table 子树内：保留结构标签，但只保留 colspan/rowspan 行列合并属性，
        # 其余 style/class/width/border 等一律丢弃；进入/离开 table 时维护深度。
        in_table = self.table_depth > 0
        if tag == 'table':
            self.table_depth += 1
            in_table = True
        if in_table:
            # 结构标签保留，但只保留 colspan/rowspan/span 行列合并与列数属性。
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
        # 只保留标签名称，统一去掉 style、class、id 等属性。
        if tag in self.void_tags:  # br / hr / wbr 等自闭合标签不产生元素帧
            self._current_parts().append(f'<{tag}>')
            return
        # 开始标签写进元素帧自己的片段：命中删除规则时才能连开标签一起丢掉
        frame = _Element(tag)
        frame.parts.append(f'<{tag}>')
        self.frames.append(frame)

    def handle_endtag(self, tag):
        if tag in self.removed_content_tags:
            # 内部容器未闭合时，外层的闭合标签也能结束整段删除。
            for index in range(len(self.skip_stack) - 1, -1, -1):
                if self.skip_stack[index] == tag:
                    del self.skip_stack[index:]
                    break
            return
        if self.skip_stack or tag in self.void_tags:
            return
        # table 子树内：闭合 table 时回退深度（在取 frame 之前处理，避免误判）。
        if tag == 'table' and self.table_depth > 0:
            self.table_depth -= 1
        index = None
        for position in range(len(self.frames) - 1, -1, -1):
            if self.frames[position].tag == tag:
                index = position
                break
        if index is None:
            # 没有配对的开始标签：保持原有行为，原样补上结束标签
            self._current_parts().append(f'</{tag}>')
            return
        # 先收掉内层未闭合元素（不补结束标签，与改造前输出一致），再关闭本元素
        while len(self.frames) > index:
            frame = self.frames.pop()
            if frame.tag == tag:
                frame.parts.append(f'</{tag}>')
                frame.closed = True
            self._absorb(frame)

    def handle_startendtag(self, tag, attrs):
        if tag == 'img' and self.keep_images:
            self.handle_starttag(tag, attrs)
            return
        if self.skip_stack:
            return
        # table 子树内的自闭合结构标签（如 <col ... />）保留属性。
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
        if self.skip_stack:
            return
        # 实体已由 HTMLParser 解码，正文中的表情和组合标记在此统一删除。
        data = EMOJI_PATTERN.sub('', data)
        if not data:
            return
        text = self._current_text()
        if text is not None:
            text.append(data)  # 元素级规则用原文判定，先入缓冲
        # 句子级：删掉以 made in 开头的整句，同段其余文字保留
        data = strip_made_sentences(data)
        if not data:  # 整段被句子规则删空
            return
        if not self.frames:
            # 裸文本（不在任何元素内）：没有标签可清空，命中规则的行直接删除，
            # 同一文本节点内的其他行保留。
            lines = data.splitlines()
            kept = [line for line in lines if not self._matches_text(line)]
            if len(kept) != len(lines):
                if not any(line.strip() for line in kept):
                    return
                data = '\n'.join(kept)
            # 根层换行可能既是排版缩进，也可能分隔多行裸文本。按行压缩，
            # 避免先把 SKU 行与有效行合并后一起删除。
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
        if data.strip() and self.frames:  # 纯换行/空白不算内容
            self.frames[-1].has_payload = True

    def get_html(self):
        # 未闭合元素按原样展开（不补结束标签），保持与改造前一致的输出
        while self.frames:
            self._absorb(self.frames.pop())
        return ''.join(self.parts).strip()

def clean_body_html(body_html, *, keep_images=False, keep_tables=False):
    """默认删除图片与表格；keep_images 开启仅保留 img 的 src，keep_tables 开启则保留 table 表格。
    链接、视频及其他清洗规则始终生效。"""
    if not body_html:
        return ''
    # 邮箱/外站链接在 a 标签被基础清洗丢弃前，先删除其所在整段，避免留下客服残句。
    prepared = strip_description_policy(str(body_html))
    parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
    parser.feed(prepared)
    parser.close()
    html = parser.get_html()
    # 删过表格或图片才删指向它们的句子；普通描述中的 size chart 用词不受影响。
    refs_dirty = parser.removed_tables > 0 or parser.removed_images > 0
    # 关闭表格保留（默认）时，即使源描述没有 <table>，也清理孤立的尺码表标题，
    # 覆盖“尺码表是图片”或“只有标题没有表”的情况；保留表格时标题作为表的标签保留。
    drop_headings = not keep_tables
    if refs_dirty or drop_headings:
        without_refs = strip_table_references(html, drop_refs=refs_dirty, drop_headings=drop_headings)
        if without_refs != html:
            # 引用文字被删后可能留下嵌套空壳；在本次清洗内收尾，
            # 避免调用方必须再次清洗才能得到稳定结果。
            parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
            parser.feed(without_refs)
            parser.close()
            html = parser.get_html()
    without_policy = strip_description_policy(html, clear_policy_only=False)
    if without_policy != html:
        # 删掉内嵌货号后整理相邻空白与空壳，首次输出即是稳定结果。
        parser = CleanBodyHtmlParser(keep_images=keep_images, keep_tables=keep_tables)
        parser.feed(without_policy)
        parser.close()
        return strip_description_policy(parser.get_html(), clear_policy_only=False)
    return html
