"""将商品汇总记录解析为可预览的选项组合及款式行。"""
from itertools import islice, product as itertools_product
from urllib.parse import urlparse, urlunparse

from . import config
from common import styles_codec
from common.option_values import (
    COLOR_NAMES, SIZE_NAMES, canonical_option_name, clean_product_option_values,
    is_color_name,
)
from app.url_utils import normalize_url_dashes

# 颜色/尺码关键词识别与阶段二共用，兼容旧数据里的 products_color / products_size。


# 判断是否为阶段 02 汇总 JSON 的九字段形态；入口守卫与拆行都靠它认定输入合法。
def is_analysis_product(product):
    # option_counts + url + price 同时存在是汇总文件的稳定特征，原始 Shopify 商品没有这组键
    return "option_counts" in product and "url" in product and "price" in product


# 汇总形态的 options（{列名: 取值或 颜色→图}）转成统一的 [{name, values}] 列表。
def analysis_options(product, selected_options=None, skip_options=None):
    product = clean_product_option_values(product)
    return _analysis_options(product, selected_options, skip_options)


def _analysis_options(product, selected_options=None, skip_options=None):
    """内部入口：调用方已经清洗选项及颜色键。"""
    options = []
    selected = None if selected_options is None else {
        canonical_option_name(name).casefold() for name in selected_options
    }
    # 勾选任一别名就放行该维度的全部写法，避免同一维度因语言或复数不同被漏掉。
    if selected is not None:
        if selected & COLOR_NAMES:
            selected |= COLOR_NAMES
        if selected & SIZE_NAMES:
            selected |= SIZE_NAMES
    skip = [n.casefold() for n in (skip_options or [])]
    for entry in product.get("options", []):
        for name, values in entry.items():
            output_name = canonical_option_name(name)
            if str(name or "").strip().casefold() == "type" and isinstance(values, list) and len(values) > 1:
                output_name = "Style"
            if selected is not None and output_name.casefold() not in selected:
                continue
            # SKIP_OPTIONS 按「包含」判断（如 ships from），因为这类列名常带前后修饰词
            if any(n in name.casefold() for n in skip):
                continue
            options.append({"name": output_name, "values": list(values)})
    # 颜色必须排在第一列：styles1 的首段和每个组合的图片都按第一列取
    options.sort(key=lambda opt: 0 if is_color_name(opt["name"]) else 1)
    return options


# 组合取值一律转文本，None 转空串，避免拼接结果里出现字面 None。
def format_combo_value(value):
    return "" if value is None else str(value)


# 把商品的选项整理成「颜色优先、命名规范」的列表，供拆行与拼 styles 使用。
def get_sorted_options(product, skip_options=None):
    return analysis_options(product, skip_options=skip_options)


# 把界面上的「颜色/尺码上限」文本转成 {列名: 正整数}；非法输入直接报错，别当成没限制。
def normalize_option_limits(option_limits=None):
    limits = {}
    for name, value in (option_limits or {}).items():
        text = '' if value is None else str(value).strip()
        if not text:
            continue  # 留空表示该列不限，不参与拆行
        if not text.isdecimal() or int(text) < 1:
            raise ValueError(f'{name} 上限必须为正整数，或留空')
        limits[canonical_option_name(name).casefold()] = int(text)
    return limits


# 按上限截断每列取值：查不到上限时切片上界是 None，等于整列保留。
def limit_option_values(options, option_limits=None):
    limits = normalize_option_limits(option_limits)
    return [dict(opt, values=list(opt.get('values', []))[:limits.get(opt['name'].strip().casefold())])
            for opt in options]


# 惰性生成笛卡尔积，避免在预览取前几行前先创建全部组合。
def build_option_combos(options):
    value_groups = [[format_combo_value(value) for value in option.get("values", [])] for option in options]
    # 无选项时 product() 自然产出一个空组合；任一维度为空时不产出组合。
    return itertools_product(*value_groups)


# 取商品的「代表价」：一行商品只能有一个价格。
# 阶段二落库时已把 price/compare 折成 USD 并做过两价互补，这里只做包装，不再联网换算、也不统计变体众数。
def product_modal_prices(product):
    return {"price": product["price"], "compare_at_price": product["compare_at_price"],
            "currency": product.get("currency") or "USD"}


# 给图片地址插入尺寸后缀（Shopify CDN 按 文件名_宽x高.扩展名 出缩放图）。
# 600x600 是清晰度与整表体积的折中：原图动辄几 MB，链接虽不占体积但下游加载和核对都慢。
def format_image_url(url, size="600x600"):
    if not url:
        return ""
    # 先归一破折号，否则同一张图会因为 -/‑ 等写法不同被当成两张，导致去重失效
    parsed = urlparse(normalize_url_dashes(url))
    path = parsed.path
    dot_index = path.rfind(".")
    slash_index = path.rfind("/")
    # 只有「路径确实带扩展名」且「还没加过该尺寸后缀」时才插入，否则会拼出 _600x600_600x600
    if dot_index > slash_index and not path[:dot_index].endswith(f"_{size}"):
        path = f"{path[:dot_index]}_{size}{path[dot_index:]}"
    return urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, parsed.query, parsed.fragment))


# 转义 styles 保留字符（\\ & # @），否则取值里的这些字符会被下游当成分隔符，切出的段就错位了。
# 反斜杠必须最先替换，不然会把后面几步刚加进去的反斜杠再转义一遍。
def _style_escape(value):
    return styles_codec.escape(value)


# 算出「这件商品要写哪些组合」，并带上代表价与每个组合的颜色图。
def selected_product_combinations(product, selected_options=None, skip_options=None, option_limits=None,
                                  max_entries=None):
    product = clean_product_option_values(product)
    return _selected_product_combinations(
        product, selected_options, skip_options, option_limits, max_entries=max_entries)


def _selected_product_combinations(product, selected_options=None, skip_options=None, option_limits=None,
                                   max_entries=None):
    """内部入口：维度和值、颜色图片映射使用同一份已清洗数据。"""
    # 颜色 -> 图片 的映射阶段 02 已经配好，直接取用，不再回查 variant/image_id
    options = _analysis_options(product, selected_options, skip_options)
    options = limit_option_values(options, option_limits)
    if max_entries == 0:
        return options, product_modal_prices(product), []
    colors = next((values for entry in product.get("options", [])
                   for key, values in entry.items() if is_color_name(key)), {})
    color_index = next((i for i, opt in enumerate(options) if is_color_name(opt["name"])), None)
    entries = []
    combos = build_option_combos(options)
    if max_entries is not None:
        combos = islice(combos, max_entries)
    for combo in combos:
        image = colors.get(combo[color_index], "") if color_index is not None else ""
        image = format_image_url(image)
        # image_status 供预览统计：hit=匹到颜色图，unlinked=有颜色列但缺图，no_opt=商品本身没有颜色列
        entries.append({"combo": combo, "image_url": image,
                        "image_status": "hit" if image else ("unlinked" if color_index is not None else "no_opt")})
    return options, product_modal_prices(product), entries


# 基类是 ValueError：上层按异常类型跳过商品，不会打断整批导出。
class InvalidProductError(ValueError):
    """商品数据超出可写入范围，应跳过该商品。"""


# 触发点见 parse_product 里的 config.MAX_STYLES_LENGTH 判断，属于「数据太大」而不是「数据坏了」。
class StylesTooLongError(InvalidProductError):
    """styles1 超过单元格长度上限，可跳过该商品。"""


# 从已经拼好的 styles1 反解出款式图列表：option_split 在「只留本块颜色图」时用它，
# 比重新推断图片顺序更不容易和款式串错位。
def style_image_urls(styles):
    seen = []
    seen_set = set()
    parts = styles_codec.split(str(styles or ""), "#")
    segments = parts[1:] if len(parts) > 1 else []  # 首段是属性名，不是组合片段，跳过
    for seg in segments:
        # 找第一个未转义的 @，属性里的 @ 和 URL 内的 @ 都原样保留。
        opt_text, sep, image = styles_codec.partition_image(seg)
        # 必须同时有 $（说明带价格段）才算真正的组合片段，纯文本段不能当图
        if not sep or opt_text.rfind("$") == -1 or not image or image in seen_set:
            continue
        seen.append(image)
        seen_set.add(image)
    return seen


# 汇总形态的 src_links：颜色图全留，再补充去重后的相册主图。
def _build_src_links(images, style_images, gallery_image_limit=4):
    """合并已完成尺寸格式化的图集和款式图。"""
    style_images = list(dict.fromkeys(src for src in style_images if src))
    style_set = set(style_images)
    try:
        gallery_image_limit = max(0, int(gallery_image_limit))
    except (TypeError, ValueError):
        gallery_image_limit = 4
    main_images = [src for src in images if src and src not in style_set][:gallery_image_limit]
    return "#".join(style_images + main_images)


# 十字段行的生成入口：一行 = 一个（被切块后的）商品，列顺序见 config.CSV_FIELDS。
# 标题与链接直接取自汇总记录自身的 fennei / url，不需要调用方再传一份。
def parse_product(data, selected_options=None, option_limits=None, gallery_image_limit=4):
    product = clean_product_option_values(data.get("product", data))
    options, prices, entries = _selected_product_combinations(
        product, selected_options, skip_options=config.SKIP_OPTIONS, option_limits=option_limits)
    segments = []
    for entry in entries:
        parts = []
        for index, value in enumerate(entry["combo"]):
            if index:
                # 首列取值不写属性名（整串最前面已经写过），其余列都要「名+值」成对
                parts.append(_style_escape(options[index]["name"]))
            parts.append(_style_escape(value))
        segment = f"{'&'.join(parts)}${prices['price']}${prices['compare_at_price']}"
        if entry["image_url"]:
            segment += f"@{entry['image_url']}"
        segments.append(segment)
    styles = "#".join(segments)
    if options:
        styles = f"{_style_escape(options[0]['name'])}#{styles}"
    # 上限在这里把关：超限就抛，让 analyzer 跳过该商品，而不是截断出反解不了的串
    if len(styles) > config.MAX_STYLES_LENGTH:
        raise StylesTooLongError(f"styles1 长度 {len(styles)} 超过上限 {config.MAX_STYLES_LENGTH}")
    # 十字段来源：title 用分类名（fennei）、name 用商品标题；styles2/styles3 固定留空给后续流程；
    # 汇总文件的 body_html 已在阶段 02 清洗过，所以直接传给 details
    # 该设置只控制没有输出 Color 维度的商品；带颜色商品仍最多补四张相册图。
    has_color = any(is_color_name(option.get("name")) for option in options)
    gallery_limit = 4 if has_color else gallery_image_limit
    return {
        "title": product["fennei"], "name": product["title"],
        "price1": prices["price"], "price2": prices["compare_at_price"],
        "styles1": styles, "styles2": "", "styles3": "",
        "src_links": _build_src_links([format_image_url(src) for src in product["images"]],
                                      [entry["image_url"] for entry in entries], gallery_limit),
        "link-href": normalize_url_dashes(product["url"]), "details": product["body_html"],
        "md5": product.get("md5", ""),
    }
