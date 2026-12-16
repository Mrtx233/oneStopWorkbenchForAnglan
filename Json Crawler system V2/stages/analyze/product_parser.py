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



def is_analysis_product(product):
    """根据是否同时含有 option_counts、url 和 price 判断记录是否符合汇总数据的基本结构。"""
    return "option_counts" in product and "url" in product and "price" in product


def analysis_options(product, selected_options=None, skip_options=None):
    """清洗商品选项，按选择和排除条件返回维度名称及取值列表。"""
    product = clean_product_option_values(product)
    return _analysis_options(product, selected_options, skip_options)


def _analysis_options(product, selected_options=None, skip_options=None):
    """筛选已清洗的维度并将颜色排在首位，将多值 Type 列改名为 Style。"""
    options = []
    selected = None if selected_options is None else {
        canonical_option_name(name).casefold() for name in selected_options
    }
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
            if any(n in name.casefold() for n in skip):
                continue
            options.append({"name": output_name, "values": list(values)})
    options.sort(key=lambda opt: 0 if is_color_name(opt["name"]) else 1)
    return options


def format_combo_value(value):
    """将组合中的选项值转为字符串，None 转为空字符串。"""
    return "" if value is None else str(value)


def get_sorted_options(product, skip_options=None):
    """返回颜色优先的规范化选项列表，跳过名称中包含排除词的维度。"""
    return analysis_options(product, skip_options=skip_options)


def normalize_option_limits(option_limits=None):
    """规范维度名并将非空上限转为正整数，遇到非法上限时抛出 ValueError。"""
    limits = {}
    for name, value in (option_limits or {}).items():
        text = '' if value is None else str(value).strip()
        if not text:
            continue
        if not text.isdecimal() or int(text) < 1:
            raise ValueError(f'{name} 上限必须为正整数，或留空')
        limits[canonical_option_name(name).casefold()] = int(text)
    return limits


def limit_option_values(options, option_limits=None):
    """按各维度上限截取取值列表，返回新的选项列表，未设上限的维度保留全部值。"""
    limits = normalize_option_limits(option_limits)
    return [dict(opt, values=list(opt.get('values', []))[:limits.get(opt['name'].strip().casefold())])
            for opt in options]


def build_option_combos(options):
    """返回各选项值的笛卡尔积迭代器。没有维度时产生一个空组合，存在空维度时不产生组合。"""
    value_groups = [[format_combo_value(value) for value in option.get("values", [])] for option in options]
    return itertools_product(*value_groups)


def product_modal_prices(product):
    """读取汇总记录中的售价、划线价和币种，缺少币种时默认使用 USD。"""
    return {"price": product["price"], "compare_at_price": product["compare_at_price"],
            "currency": product.get("currency") or "USD"}


def format_image_url(url, size="600x600"):
    """统一网址横杠，在图片扩展名前补上指定的尺寸后缀，保留查询参数并避免重复添加。"""
    if not url:
        return ""
    parsed = urlparse(normalize_url_dashes(url))
    path = parsed.path
    dot_index = path.rfind(".")
    slash_index = path.rfind("/")
    if dot_index > slash_index and not path[:dot_index].endswith(f"_{size}"):
        path = f"{path[:dot_index]}_{size}{path[dot_index:]}"
    return urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, parsed.query, parsed.fragment))


def _style_escape(value):
    """按款式编码规则转义属性名或取值中的保留字符。"""
    return styles_codec.escape(value)


def selected_product_combinations(product, selected_options=None, skip_options=None, option_limits=None,
                                  max_entries=None):
    """清洗商品后返回所选维度、商品价格和带颜色图的组合，可限制展开数量。"""
    product = clean_product_option_values(product)
    return _selected_product_combinations(
        product, selected_options, skip_options, option_limits, max_entries=max_entries)


def _selected_product_combinations(product, selected_options=None, skip_options=None, option_limits=None,
                                   max_entries=None):
    """用同一份清洗结果匹配颜色图片并标注命中状态，展开上限为零时仅返回维度和价格及空列表。"""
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
        entries.append({"combo": combo, "image_url": image,
                        "image_status": "hit" if image else ("unlinked" if color_index is not None else "no_opt")})
    return options, product_modal_prices(product), entries


class InvalidProductError(ValueError):
    """商品数据超出可写入范围，应跳过该商品。"""


class StylesTooLongError(InvalidProductError):
    """styles1 超过单元格长度上限，可跳过该商品。"""


def style_image_urls(styles):
    """按出现顺序从带价格的款式片段中提取非空图片地址并去重。"""
    seen = []
    seen_set = set()
    parts = styles_codec.split(str(styles or ""), "#")
    segments = parts[1:] if len(parts) > 1 else []
    for seg in segments:
        opt_text, sep, image = styles_codec.partition_image(seg)
        if not sep or opt_text.rfind("$") == -1 or not image or image in seen_set:
            continue
        seen.append(image)
        seen_set.add(image)
    return seen


def _build_src_links(images, style_images, gallery_image_limit=4):
    """先排列去重后的款式图，再按上限补充未用于款式的相册图，返回以井号分隔的地址串。"""
    style_images = list(dict.fromkeys(src for src in style_images if src))
    style_set = set(style_images)
    try:
        gallery_image_limit = max(0, int(gallery_image_limit))
    except (TypeError, ValueError):
        gallery_image_limit = 4
    main_images = [src for src in images if src and src not in style_set][:gallery_image_limit]
    return "#".join(style_images + main_images)


def parse_product(data, selected_options=None, option_limits=None, gallery_image_limit=4):
    """将单件商品的选项组合、价格和图片编码为导出行，款式串超长时抛出 StylesTooLongError。

    含颜色维度时最多补四张相册图，未输出颜色维度时使用调用方指定的补图数量。
    """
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
    if len(styles) > config.MAX_STYLES_LENGTH:
        raise StylesTooLongError(f"styles1 长度 {len(styles)} 超过上限 {config.MAX_STYLES_LENGTH}")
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
