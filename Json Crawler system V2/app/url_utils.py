"""URL 横杠修复与 Unicode 请求编码，保留路径、地区前缀和参数结构。"""
import re
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2043\u2212\u2e3a\u2e3b\ufe58\ufe63\uff0d"
_DASH_TRANSLATION = str.maketrans({char: "-" for char in _DASHES})
_ENCODED_DASHES = re.compile(
    "|".join(re.escape(quote(char, safe="")) for char in _DASHES), re.IGNORECASE,
)
_DOMAIN_LABEL = r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*"
_DOMAIN_IN_FILENAME = re.compile(
    _DOMAIN_LABEL
    + r"(?:\." + _DOMAIN_LABEL + r")*\.[a-zA-Z]{2,}(?![a-zA-Z0-9-])"
)


def detect_domain_from_filename(path):
    """从文件名中提取第一个域名并转为小写，忽略 wp- 前缀，未匹配时返回空字符串。"""
    stem = Path(path).stem
    if stem.lower().startswith("wp-"):
        stem = stem[3:]
    match = _DOMAIN_IN_FILENAME.search(stem)
    return match.group(0).lower() if match else ""


def normalize_url_dashes(url):
    """去除首尾空白，把 Unicode 横杠及其百分号编码统一为 ASCII 连字符。"""
    value = str(url or "").strip().translate(_DASH_TRANSLATION)
    return _ENCODED_DASHES.sub("-", value)


def normalize_request_url(url):
    """统一横杠并对路径、查询和片段进行 UTF-8 百分号编码，保留已有转义和组件分隔符。"""
    value = normalize_url_dashes(url)
    if not value:
        return value
    parsed = urlsplit(value)

    def encode(component, safe):
        """按组件允许的字符集编码，转义孤立百分号，并将合法转义中的十六进制字母转为大写。"""
        component = re.sub(r'%(?![0-9a-fA-F]{2})', '%25', component)
        encoded = quote(component, safe=safe + '%', encoding='utf-8')
        return re.sub(r'%[0-9a-fA-F]{2}', lambda match: match.group(0).upper(), encoded)

    return urlunsplit((
        parsed.scheme, parsed.netloc,
        encode(parsed.path, "/:@!$&'()*+,;="),
        encode(parsed.query, "/?:@!$&'()*+,;="),
        encode(parsed.fragment, "/?:@!$&'()*+,;="),
    ))
