"""删除货号、店铺政策与引流文案，清空纯政策描述并合并重复商品段落。"""
import re
from dataclasses import dataclass, field
from html import escape, unescape
from html.parser import HTMLParser


# 按要求做不区分大小写的子串检查，currenc 同时覆盖 currency / currencies。
DESCRIPTION_KEYWORDS = (
    'Product ID',
    'SPU',
    'Article',
    'shipping',
    'delivery',
    'refund',
    'return',
    'payment',
    'paypal',
    'credit card',
    'currenc',
    'privacy',
    'personal information',
    'terms',
    '@',
    'artswardrobe',
    'wowweary',
    'artsweary',
    'users-care',
    'supportmail',
    'marvelousee',
    'facebook',
    'instagram',
    'see more',
    'why us',
    'sold out',
    'tracking',
    'insurance',
    'tax',
    'duties',
    'postal',
    'courier',
    'customs',
    'ShippingDelivery',
    'after-sale',
    'youtube',
    'tiktok',
    'twitter',
    'pinterest',
    'Anniversary promotion',
    'Thank you very much for visiting our store',
    'Happy Shopping',
    'Add to Cart',
    'Trusted by 10K+ happy customers',
    'Price is limited',
    'How to choose your size',
    'Fit Finder',
    'Size guide help you',
    # 供应来源、跨境属性、销售区域及品牌授权：整行删除字段名和字段值。
    'Source Type',
    'Cross-border',
    'Main Downstream Sales Regions',
    'Brand',
    'Own Brand Available for Authorization',
)


def _term_pattern(term):
    """将关键词转为正则片段，兼容词间空白和不同形式的连字符。"""
    return r'\s*'.join(re.escape(word).replace(r'\-', r'[-\s\u2010-\u2015]*')
                       for word in term.split())


def _keyword_pattern(term):
    """编译忽略大小写的关键词模式，仅在 Brand 用作行首字段名时匹配它。"""
    if term == 'Brand':
        return re.compile(r'(?m:^\s*brand\s*(?:[:：=]|$))', re.I)
    return re.compile(_term_pattern(term), re.I)


KEYWORD_PATTERNS = {term: _keyword_pattern(term) for term in DESCRIPTION_KEYWORDS}
KEYWORD_PATTERN = re.compile('|'.join(pattern.pattern for pattern in KEYWORD_PATTERNS.values()), re.I)

_SOURCE_METADATA_TERMS = (
    'Source Type',
    'Cross-border',
    'Main Downstream Sales Regions',
    'Brand',
    'Own Brand Available for Authorization',
)
SOURCE_METADATA_PATTERN = re.compile(
    r'(?m)^\s*(?:'
    + '|'.join(_term_pattern(term) for term in _SOURCE_METADATA_TERMS)
    + r')\s*(?:[:：=]|$)',
    re.I,
)


POLICY_PATTERN = re.compile(
    KEYWORD_PATTERN.pattern
    # 处理、备货、测试、收货时效，如 processing time、receiving time。
    + r'|\b(?:processing|stocking|test|receiving)\s*time\b'
    + r'|\bpre[-\s]?order\b|\bship\s+internationally\b'
    + r'|\bhow\s+do\s+i\s+track\s+my\s+order\b'
    + r'|\bsatisfaction\s+guarantee\b|\brisk[-\s]?free\s+purchase\b'
    + r'|\bhow\s+do\s+i\s+pay\s+for\s+my\s+order\b'
    # 借记卡、信用卡/借记卡、3D Secure 验证及发卡机构说明。
    + r'|\b(?:credit\s*/\s*)?debit\s*card\b|\b3d\s*secure\b|\bcard\s*issuer\b'
    + r'|\bssl\b|\bsecure\s+sockets?\s+layer\b|\bcookies?\b|\bgdpr\b'
    + r'|\binformation\s+we\s+collect\b|预购|退款|退货|换货'
    # “获一万多名顾客信赖”的促销话术，兼容 10K、10 K 和可选加号。
    + r'|\btrusted\s+by\s+10\s*k\s*\+?\s*happy\s*customers\b'
    + r'|\bhow\s+to\s+choose\s+(?:your|the\s+right)\s+size\b'
    + r'|\bsize\s+guides?\s+(?:can\s+)?help\s+you\b',
    re.I,
)

POLICY_HEADING_PATTERN = re.compile(
    r'(?:standard\s+|international\s+|worldwide\s+)?shipping(?:\s+(?:information|policy|cost))?'
    r'|(?:returns?|refunds?)(?:\s+policy|\s*(?:&|and)?\s*exchanges?)?'
    r'|\d+[-\s]day\s+no\s+questions\s+asked\s+return'
    r'|payment(?:\s+methods?)?|privacy(?:\s+policy)?|terms(?:\s+and\s+conditions)?'
    r'|after[-\s]?sale(?:\s+service)?|satisfaction\s+guarantee|risk[-\s]?free\s+purchase'
    r'|why\s*us|fit\s*finder|how\s+to\s+choose\s+your\s+size'
    r'|anniversary\s+promotion|happy\s+shopping',
    re.I,
)

IDENTIFIER_PATTERN = re.compile(
    # Product ID 标签忽略大小写；编号必须是 10 位大写字母/数字，后面不能紧接字母数字。
    r'(?i:product\s*id)\s*[:：#=\-]?\s*[A-Z0-9]{10}(?![A-Za-z0-9])'
    # SPU（可带“货号”）、Article number / Article no.，兼容常见分隔符。
    r'|(?i:spu(?:\s*货号)?|article\s*(?:number|no\.?))\s*[:：#=\-]?\s*'
    # 上一分支的编号须含数字，可用连字符/下划线连接字母数字段。
    r'(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*'
)
VOID_TAGS = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
             'link', 'meta', 'param', 'source', 'track', 'wbr'}
BLOCK_TAGS = {'address', 'article', 'aside', 'blockquote', 'dd', 'details',
              'div', 'dl', 'dt', 'fieldset', 'figcaption', 'figure', 'footer',
              'form', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'header', 'hr',
              'li', 'main', 'nav', 'ol', 'p', 'pre', 'section', 'summary',
              'table', 'tbody', 'td', 'tfoot', 'th', 'thead', 'tr', 'ul'}
PARAGRAPH_TAGS = {'p', 'li', 'td', 'th', 'dt', 'dd', 'pre', 'figcaption',
                  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'summary'}
TABLE_TAGS = {'table', 'colgroup', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th'}
HIDDEN_TAGS = {'script', 'style', 'template', 'noscript', 'svg', 'video', 'iframe', 'object'}
# 商品字段线索：在原始正文中识别，防止正常商品描述被误判为纯政策页。
PRODUCT_FIELD_PATTERN = re.compile(
    r'\b(?:spu|sku|fabric|pattern|product\s*(?:id|details|description|features)|size\s*(?:chart|table)|model)\b'
    r'|面料|材质|成分|图案|领型|袖长|衣长|版型|模特|商品详情|产品详情|尺码表',
    re.I,
)

# 更宽的商品内容线索：用于拆分混排段落，以及判断清洗后是否仍有商品信息。
PRODUCT_INFO_PATTERN = re.compile(
    PRODUCT_FIELD_PATTERN.pattern
    + r'|\b(?:material|composition|neckline|sleeves?|length|waist|bust|hips?|lining|'
    r'color|colour|measurements?|dimensions?|weight|package|fit|style|occasion)\s*[:：]'
    r'|\b(?:cotton|polyester|chiffon|linen|wool|silk|denim|leather|lace|knit|'
    r'corduroy|viscose|spandex|elastane|nylon|rayon|velvet|satin|fleece|'
    r'dress|shirt|blouse|pants|trousers|skirt|jacket|coat|sweater|hoodie|'
    r'neckline|sleeves?|pockets?|drawstring|embroidered|floral|stretchy)\b',
    re.I,
)

FAQ_TITLE_PATTERN = re.compile(
    r'^(?:faq(?:s)?|frequently\s+asked\s+questions|questions\s*(?:and|&)\s*answers'
    r'|help\s*cent(?:er|re)|customer\s*(?:service|support)|contact\s*us)\b', re.I,
)

GENERIC_SERVICE_PATTERN = re.compile(
    r'^(?:faq(?:s)?|frequently\s+asked\s+questions|questions\s*(?:and|&)\s*answers'
    r'|contact\s*us|need\s*help|customer\s*(?:service|support)|help\s*cent(?:er|re)'
    r'|welcome(?:\s+to\s+our\s+(?:store|shop))?)[\s.!?:：]*$', re.I,
)

# 明确的商品章节标题：在政策删除范围内遇到时，允许恢复保留后续商品内容。
PRODUCT_HEADING_PATTERN = re.compile(
    r'(?:product\s*)?(?:details|description|features|specifications)'
    r'|about\s+this\s+product|fabric(?:\s*(?:and|&)\s*care)?|material|pattern'
    r'|size\s*(?:chart|table)(?:\s+for\s+\w+)?|model(?:\s+(?:info|information))?', re.I,
)


def _normalized(text):
    """解码 HTML 实体、去除零宽字符并统一连字符，供规则匹配使用。"""
    text = re.sub(r'[\u200b-\u200d\ufeff]', '', unescape(text))
    return re.sub(r'[\u2010-\u2015]', '-', text)


@dataclass
class _Text:
    value: str


@dataclass
class _Node:
    tag: str
    attrs: list = field(default_factory=list)
    children: list = field(default_factory=list)
    closed: bool = False


def _text(node):
    """递归拼接节点文本，在块级子节点前后加换行以保留段落边界。"""
    if isinstance(node, _Text):
        return node.value
    return ''.join(('\n' + _text(child) + '\n') if isinstance(child, _Node)
                   and child.tag in BLOCK_TAGS else _text(child)
                   for child in node.children)


def _policy_text(node):
    """在正文后附上链接地址，使仅出现在 href 中的邮箱和关键词也能参与过滤。"""
    def links(current):
        """按文档顺序收集当前子树中所有非空的超链接地址。"""
        if isinstance(current, _Text):
            return []
        values = [value for name, value in current.attrs
                  if current.tag == 'a' and name == 'href' and value]
        for child in current.children:
            values.extend(links(child))
        return values

    addresses = links(node)
    return _text(node) + ('\n' + '\n'.join(addresses) if addresses else '')


def _drop_hidden_nodes(node):
    """从树中递归移除脚本、样式和媒体容器及其全部内容。"""
    node.children = [child for child in node.children
                     if not isinstance(child, _Node) or child.tag not in HIDDEN_TAGS]
    for child in node.children:
        if isinstance(child, _Node):
            _drop_hidden_nodes(child)


def _split_mixed_paragraphs(root):
    """按 br 拆开兼含政策和商品信息的段落。含 @ 的段落保持完整，供后续整段过滤。"""
    def split_inline(node):
        """按 br 分组文本，为每组重建原有的行内标签和属性。"""
        if isinstance(node, _Text):
            return [[node]]
        if node.tag == 'br':
            return [[], []]
        groups = [[]]
        for child in node.children:
            pieces = split_inline(child)
            groups[-1].extend(pieces[0])
            groups.extend(pieces[1:])
        return [[_Node(node.tag, list(node.attrs), group, node.closed)] if group else []
                for group in groups]

    def has_break(node):
        """判断当前节点或其后代是否含有 br 换行标签。"""
        return isinstance(node, _Node) and (node.tag == 'br' or
               any(has_break(child) for child in node.children))

    def visit(node):
        """递归查找符合拆分条件的段落，并在父节点中原位替换为拆分结果。"""
        children = []
        for child in node.children:
            if isinstance(child, _Node):
                text = _normalized(_policy_text(child))
                if (child.tag == 'p' and has_break(child) and '@' not in text
                        and POLICY_PATTERN.search(text) and PRODUCT_INFO_PATTERN.search(text)):
                    for group in split_inline(child):
                        children.extend(group)
                    continue
                visit(child)
            children.append(child)
        node.children = children

    visit(root)


class _DescriptionTree(HTMLParser):
    def __init__(self):
        """创建描述树的虚拟根节点，并以根节点初始化解析栈。"""
        super().__init__(convert_charrefs=True)
        self.root = _Node('')
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        """将新标签挂到当前节点下，只有可包含内容的标签才入栈。"""
        node = _Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        """创建自闭合节点，对非空元素立即执行闭合处理。"""
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        """标记最近的同名元素已闭合，并弹出它和未闭合的后代。"""
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                self.stack[index].closed = True
                del self.stack[index:]
                break

    def handle_data(self, data):
        """将解析出的文字作为文本叶节点追加到当前元素。"""
        self.stack[-1].children.append(_Text(data))


def _remove_identifiers(root):
    """在拼接文本中定位货号，再映射回各文本节点，删除跨行内标签的编号及其标签文字。"""
    fragments, leaves = [], []
    offset = 0

    def visit(node):
        """按文档顺序拼接文本，记录每个叶节点的起止偏移并计入块边界的换行。"""
        nonlocal offset
        if isinstance(node, _Text):
            leaves.append((node, offset, offset + len(node.value)))
            fragments.append(node.value)
            offset += len(node.value)
            return
        if node.tag in BLOCK_TAGS:
            fragments.append('\n')
            offset += 1
        for child in node.children:
            visit(child)
        if node.tag in BLOCK_TAGS:
            fragments.append('\n')
            offset += 1

    visit(root)
    matches = list(IDENTIFIER_PATTERN.finditer(''.join(fragments)))
    match_index = 0
    for leaf, start, end in leaves:
        while match_index < len(matches) and matches[match_index].end() <= start:
            match_index += 1
        cursor, kept = 0, []
        for match in matches[match_index:]:
            if match.start() >= end:
                break
            left, right = max(0, match.start() - start), min(end - start, match.end() - start)
            kept.append(leaf.value[cursor:left])
            cursor = right
        kept.append(leaf.value[cursor:])
        leaf.value = ''.join(kept)


def _heading(node):
    """识别标题及其单层或多层包装，返回级别和标题文本，无法识别时返回 None。"""
    if isinstance(node, _Text) or node.tag in TABLE_TAGS:
        return None
    if re.fullmatch(r'h[1-6]', node.tag):
        return int(node.tag[1]), _text(node)
    meaningful = [child for child in node.children
                  if not isinstance(child, _Text) or child.value.strip()]
    if len(meaningful) == 1 and isinstance(meaningful[0], _Node):
        child = meaningful[0]
        if child.tag in {'b', 'strong'} and len(_text(child)) <= 160:
            return 6, _text(child)
        nested = _heading(child)
        if nested is not None:
            return nested
    text = _normalized(_text(node)).strip()
    if node.tag in {'p', 'div', 'summary'} and text and len(text) <= 160:
        title = text.rstrip(':：').strip()
        if (text.isupper() or text.endswith('?') or POLICY_HEADING_PATTERN.fullmatch(title)
                or PRODUCT_HEADING_PATTERN.fullmatch(title)):
            return 6, text
    return None


def _policy_heading(text):
    """判断标题是否开始政策章节，排除只需局部清理的货号标记。"""
    text = _normalized(text)
    return (POLICY_PATTERN.search(text) is not None
            and re.search(r'product\s*id|spu|article', text, re.I) is None)


def _leading_heading(node):
    """沿首个非空子节点向下查找开头的标题，找不到时返回 None。"""
    if isinstance(node, _Text):
        return None
    heading = _heading(node)
    if heading is not None:
        return heading
    for child in node.children:
        if isinstance(child, _Text) and not child.value.strip():
            continue
        return _leading_heading(child)
    return None


def _is_block(node):
    """判断当前节点是否为块级元素或包含块级后代。"""
    return isinstance(node, _Node) and (node.tag in BLOCK_TAGS or
           any(_is_block(child) for child in node.children))


def _remove_source_metadata(root):
    """从描述树中删除标有供应来源、销售地区或品牌等信息的文本行和表格行。"""
    def split_inline(node):
        """按文本换行和 br 拆分行内节点，保留其他空元素并重建各行的标签结构。"""
        if isinstance(node, _Text):
            return [[_Text(line)] for line in re.split(r'\r\n|[\r\n]', node.value)]
        if node.tag == 'br':
            return [[], []]
        if node.tag in VOID_TAGS:
            return [[node]]
        groups = [[]]
        for child in node.children:
            pieces = split_inline(child)
            groups[-1].extend(pieces[0])
            groups.extend(pieces[1:])
        return [[_Node(node.tag, list(node.attrs), group, node.closed)] if group else []
                for group in groups]

    def matches(nodes):
        """拼接并规范化一组节点的文字，返回首个来源字段的匹配结果或 None。"""
        def metadata_text(node):
            """提取来源字段匹配所需的文本，将 br 和块元素边界转换为换行。"""
            if isinstance(node, _Text):
                return node.value
            if node.tag == 'br':
                return '\n'
            return ''.join((('\n' + metadata_text(child) + '\n')
                            if isinstance(child, _Node) and child.tag in BLOCK_TAGS
                            else metadata_text(child)) for child in node.children)

        text = ''.join(metadata_text(node) for node in nodes)
        return SOURCE_METADATA_PATTERN.search(_normalized(text))

    def visit(node):
        """逐块过滤来源字段，命中表格行时连同其他单元格一起移除。"""
        kept, inline = [], []

        def flush_inline():
            """过滤累积的行内内容，用 br 连接剩余行并清空缓冲区。"""
            if not matches(inline):
                kept.extend(inline)
            else:
                groups = [[]]
                for child in inline:
                    pieces = split_inline(child)
                    groups[-1].extend(pieces[0])
                    groups.extend(pieces[1:])
                lines = [group for group in groups if group and not matches(group)]
                for index, group in enumerate(lines):
                    if index:
                        kept.append(_Node('br'))
                    kept.extend(group)
            inline.clear()

        for child in node.children:
            if not _is_block(child):
                inline.append(child)
                continue
            flush_inline()
            # 属性表常将字段名和值分成两个单元格，整行删除才不会留下 Factory Direct 等值。
            if child.tag == 'tr' and matches([child]):
                continue
            visit(child)
            kept.append(child)
        flush_inline()
        node.children = kept

    visit(root)


def _filter_node(node):
    """递归过滤政策段落和章节，返回保留的节点或 None，命中的表格单元格只清空内容。

    遇到政策标题时跳过后续内容，直到出现同级或更高级的非政策标题，或明确的商品章节标题。
    """
    text = _normalized(_policy_text(node))
    if node.tag and (node.tag in PARAGRAPH_TAGS or
                     not any(_is_block(child) for child in node.children)):
        if POLICY_PATTERN.search(text):
            if node.tag in {'td', 'th'}:
                node.children = []
                return node
            return None
    kept, inline = [], []
    skip_level = None

    def flush_inline():
        """在保留区按行过滤裸文本，将带行内标签的内容合并后判断，最后清空缓冲区。"""
        if inline and skip_level is None:
            if all(isinstance(child, _Text) for child in inline):
                for child in inline:
                    value = ''.join(line for line in child.value.splitlines(keepends=True)
                                    if not POLICY_PATTERN.search(_normalized(line)))
                    if value:
                        kept.append(_Text(value))
            elif not POLICY_PATTERN.search(_normalized(''.join(_policy_text(child) for child in inline))):
                kept.extend(inline)
        inline.clear()

    for child in node.children:
        if not _is_block(child):
            inline.append(child)
            continue
        flush_inline()
        heading = _heading(child)
        if heading is not None:
            level, title = heading
            if _policy_heading(title):
                skip_level = level if skip_level is None else min(level, skip_level)
                continue
        if skip_level is not None:
            resume = heading or _leading_heading(child)
            if resume is not None and not _policy_heading(resume[1]):
                product_heading = PRODUCT_HEADING_PATTERN.fullmatch(
                    _normalized(resume[1]).strip().rstrip(':：').strip())
                if resume[0] <= skip_level or product_heading:
                    skip_level = None
        if skip_level is not None:
            continue
        filtered = _filter_node(child)
        if filtered is not None:
            kept.append(filtered)
    flush_inline()
    node.children = kept
    return node


def _policy_only(source_text, source_heading, filtered):
    """根据原文标题、商品字段和过滤后剩余的信息判断是否应清空整篇政策或客服文案。"""
    faq_page = FAQ_TITLE_PATTERN.search(source_text.strip()) is not None
    if PRODUCT_FIELD_PATTERN.search(source_text) or not (POLICY_PATTERN.search(source_text) or faq_page):
        return False
    remaining = _normalized(_text(filtered)).strip()
    if PRODUCT_INFO_PATTERN.search(remaining):
        return False
    if faq_page:
        return True
    if source_heading is not None and _policy_heading(source_heading[1]):
        return True
    lines = [line.strip() for line in remaining.splitlines() if line.strip()]
    return bool(lines) and all(GENERIC_SERVICE_PATTERN.fullmatch(line) for line in lines)


def _block_key(node):
    """用标题或正文类型、规范化文本及图片地址生成去重键，无文本和图片时返回 None。"""
    text = re.sub(r'\s+', ' ', _normalized(_text(node))).strip().casefold()
    images = []

    def visit(current):
        """按出现顺序收集子树中的图片地址，区分文字相同但图片不同的段落。"""
        if isinstance(current, _Node):
            if current.tag == 'img':
                images.extend(value for name, value in current.attrs if name == 'src')
            for child in current.children:
                visit(child)

    visit(node)
    if not text and not images:
        return None
    kind = 'heading' if re.fullmatch(r'h[1-6]', node.tag) else 'body'
    return kind, text, tuple(images)


def _deduplicate(root):
    """原地合并同级重复块和跨容器重复段落，保留第一次出现的内容及表格内部的重复值。"""
    seen_paragraphs = set()

    def visit(node):
        """逐层记录同级块的去重键，在文档范围内另行检查末级段落，跳过表格内部。"""
        if node.tag == 'table':
            return
        kept, seen_siblings = [], set()
        for child in node.children:
            if not isinstance(child, _Node):
                kept.append(child)
                continue
            key = _block_key(child) if _is_block(child) else None
            if key is not None and key in seen_siblings:
                continue
            if key is not None:
                seen_siblings.add(key)
            if (key is not None and child.tag not in TABLE_TAGS
                    and _is_block(child) and not any(_is_block(item) for item in child.children)):
                if key in seen_paragraphs:
                    continue
                seen_paragraphs.add(key)
            visit(child)
            kept.append(child)
        node.children = kept

    visit(root)


def _render(node):
    """将过滤后的树转回 HTML，去掉命中关键词的标签外壳、违规属性、无来源图片及空容器。"""
    if isinstance(node, _Text):
        return escape(node.value, quote=False)
    children = ''.join(_render(child) for child in node.children)
    # article 是合法 HTML 标签，但也在零残留清单里：去掉容器，保留商品正文。
    if not node.tag or KEYWORD_PATTERN.search(node.tag):
        return children
    attrs = [(name, value) for name, value in node.attrs
             if value is not None and not POLICY_PATTERN.search(_normalized(value))
             and not KEYWORD_PATTERN.search(name)]
    if node.tag == 'img' and not any(name == 'src' and value for name, value in attrs):
        return ''
    if node.tag in VOID_TAGS:
        return '<' + node.tag + ''.join(f' {name}="{escape(value, quote=True)}"'
                                       for name, value in attrs) + '>'
    if node.tag not in TABLE_TAGS:
        visible = unescape(re.sub(r'<[^>]*>', '', children)).strip()
        if not visible and not re.search(r'<(?:img|table|colgroup|thead|tbody|tfoot|tr|td|th)\b', children):
            return ''
    attributes = ''.join(f' {name}="{escape(value, quote=True)}"' for name, value in attrs)
    return f'<{node.tag}{attributes}>' + children + (f'</{node.tag}>' if node.closed else '')


def strip_description_policy(html, *, clear_policy_only=True):
    """清除货号、来源字段和店铺文案，合并重复段落并返回 HTML。

    默认结合原文线索清空纯政策页。再次清洗已处理的描述时可关闭整页判定。
    """
    if not html:
        return html
    parser = _DescriptionTree()
    parser.feed(html)
    parser.close()
    _drop_hidden_nodes(parser.root)
    _remove_source_metadata(parser.root)
    source_text = _normalized(_policy_text(parser.root))
    source_heading = _leading_heading(parser.root)
    _remove_identifiers(parser.root)
    _split_mixed_paragraphs(parser.root)
    filtered = _filter_node(parser.root)
    if filtered is not None:
        if clear_policy_only and _policy_only(source_text, source_heading, filtered):
            return ''
        _deduplicate(filtered)
    return _render(filtered).strip() if filtered is not None else ''


def scan_description_keywords(html):
    """分别统计原始 HTML 和拼接正文中的关键词命中数，为每个关键词返回两者中的较大值。"""
    parser = _DescriptionTree()
    parser.feed(str(html or ''))
    parser.close()
    raw, text = _normalized(str(html or '')), _normalized(_text(parser.root))
    brand_raw = re.sub(r'<br\b[^>]*>', '\n', raw, flags=re.I)
    brand_text = re.sub(r'<br\b[^>]*>', '\n', text, flags=re.I)
    return {
        term: max(
            len(pattern.findall(brand_raw if term == 'Brand' else raw)),
            len(pattern.findall(brand_text if term == 'Brand' else text)),
        )
        for term, pattern in KEYWORD_PATTERNS.items()
    }
