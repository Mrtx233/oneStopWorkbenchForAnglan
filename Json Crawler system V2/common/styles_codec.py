"""款式字符串的对称转义、切分与组合；图片地址不参与属性转义。"""

RESERVED = "\\&#@"


def escape(value):
    """转义款式属性中的反斜线及保留分隔符，便于无歧义地序列化。"""
    text = "" if value is None else str(value)
    return "".join("\\" + ch if ch in RESERVED else ch for ch in text)


def unescape(text):
    """移除保留字符前用于转义的反斜线，保留其他反斜线字符。"""
    result = []
    index = 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text) and text[index + 1] in RESERVED:
            index += 1
        result.append(text[index])
        index += 1
    return "".join(result)


def split(text, separator):
    """仅按未转义的分隔符切分文本，并保留属性值中的转义形式。"""
    parts, start, index = [], 0, 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text) and text[index + 1] in RESERVED:
            index += 2
            continue
        if text[index] == separator:
            parts.append(text[start:index])
            start = index + 1
        index += 1
    parts.append(text[start:])
    return parts


def partition_image(segment):
    """按首个未转义的 @ 分离款式属性与图片地址，保留图片 URL 内的后续 @。"""
    parts = split(segment, "@")
    return (parts[0], "@", "@".join(parts[1:])) if len(parts) > 1 else (segment, "", "")


def decode_segment(segment):
    """将单个款式片段解码为选项列表、售价、划线价和图片地址。"""
    text, _, image = partition_image(segment)
    parts = text.rsplit("$", 2)
    options, sale, compare = parts if len(parts) == 3 else (text, "", "")
    values = [unescape(value) for value in split(options, "&")] if options else []
    return values, sale, compare, image


def encode_segment(values, sale, compare, image=""):
    """将选项、两种价格和可选图片地址编码为款式片段。"""
    segment = f"{'&'.join(escape(value) for value in values)}${sale}${compare}"
    return f"{segment}@{image}" if image else segment
