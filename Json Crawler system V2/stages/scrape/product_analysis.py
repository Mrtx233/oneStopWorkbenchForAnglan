"""原始 Shopify 商品转为九字段 JSON，描述在落盘前完成统一清洗。"""

from collections import Counter
from common.price_fallback import fill_missing_prices
from common.option_values import clean_product_option_values
from common.product_model import (
    OptionDimension, Product, canonical_option_name, is_color_name, is_size_name,
)
from app.url_utils import normalize_url_dashes
from . import network as network_utils



def effective_size_mode(title, use_standard_sizes=True):
    """按开关返回 standard 或 original，保留 title 参数以兼容原有调用。"""
    return 'standard' if use_standard_sizes else 'original'


def has_missing_size_details(row):
    """判断历史记录是否有正数尺码计数却缺少非空的尺码明细列表。"""
    counts = row.get("option_counts") or {}
    if not isinstance(counts, dict) or not any(
        is_size_name(name) and isinstance(count, (int, float)) and count > 0
        for name, count in counts.items()
    ):
        return False
    return not any(
        is_size_name(name) and isinstance(values, list) and values
        for entry in row.get("options") or [] if isinstance(entry, dict)
        for name, values in entry.items()
    )


def needs_size_refresh(row, use_standard_sizes=True):
    """判断是否因尺码明细缺失或模式变化而需要补采，旧记录缺少模式时按标准尺码处理。"""
    if has_missing_size_details(row):
        return True
    counts = row.get("option_counts") or {}
    mode = effective_size_mode(row.get('title', ''), use_standard_sizes)
    return (isinstance(counts, dict) and any(is_size_name(name) for name in counts)
            and row.get("size_mode", "standard") != mode)


def needs_option_refresh(row, use_standard_sizes=True):
    """判断是否需补采尺码或其他选项，检查有正数计数的维度是否缺少对应明细。"""
    if needs_size_refresh(row, use_standard_sizes):
        return True
    counts = row.get("option_counts") or {}
    if not isinstance(counts, dict):
        return False
    detailed = {
        canonical_option_name(name).casefold()
        for entry in row.get("options") or [] if isinstance(entry, dict)
        for name, values in entry.items() if isinstance(values, (list, dict)) and values
    }
    return any(
        str(name).strip() and isinstance(count, (int, float)) and count > 0
        and canonical_option_name(name).casefold() not in detailed
        for name, count in counts.items()
    )


def needs_description_refresh(row, keep_description_images=False, keep_description_tables=False):
    """判断是否需要重新采集此前未保留的描述图片或表格，关闭保留选项时无需补采。"""
    return ((bool(keep_description_images)
             and row.get('description_image_mode', 'remove') != 'keep')
            or (bool(keep_description_tables)
                and row.get('description_table_mode', 'remove') != 'keep'))


SIZE_VALUES_BY_COUNT = {
    1: ("One Size",),
    2: ("S", "M"),
    3: ("S", "M", "L"),
    4: ("S", "M", "L", "XL"),
    5: ("S", "M", "L", "XL", "2XL"),
    6: ("XS", "S", "M", "L", "XL", "2XL"),
    7: ("XS", "S", "M", "L", "XL", "2XL", "3XL"),
    8: ("XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL"),
    9: ("XXS", "XS", "S", "M", "L", "XL", "2XL", "3XL", "4XL"),
}


def standardize_size_values(size_values):
    """按尺码数量返回对应的标准序列，数量超出预设范围时返回原值列表。"""
    original = list(size_values)
    return list(SIZE_VALUES_BY_COUNT.get(len(original), original))


def skip_image_indexes(count, positions):
    """将从 1 起算的正序位置和从 -1 起算的倒序位置转换为零基下标集合，忽略零和越界值。"""
    dropped = set()
    for position in positions or []:
        if position > 0:
            if 1 <= position <= count:
                dropped.add(position - 1)
        elif position < 0:
            index = count + position
            if 0 <= index < count:
                dropped.add(index)
    return dropped


def filter_gallery_images(images, skip_positions, color_urls):
    """按原图顺序跳过指定位置，再排除已用作颜色图的链接，返回剩余相册图。"""
    dropped = skip_image_indexes(len(images), skip_positions)
    kept = [src for index, src in enumerate(images) if index not in dropped]
    used = {url for url in (color_urls or []) if url}
    return [src for src in kept if src not in used]


def parse_product_object(data, *, url, title, fennei, skip_positions=None, currency="", use_standard_sizes=True,
                  keep_description_images=False, keep_description_tables=False, md5="", project_dir=None,
                  description_to_ul=False):
    """将 Shopify 商品解析为 Product，保留分类、链接标识和各选项的明细。

    分别取变体售价与划线价的众数并互补缺失值，按商品数据、传入币种、店铺接口
    的顺序确定币种，再尝试换算为美元。每种颜色取首张可匹配的变体图，
    从相册中排除颜色图和指定位置的图片，并按设置处理尺码和商品描述。
    描述按原有四步清洗，description_to_ul 开启后再把全部文本提取为无序列表。
    """
    product = clean_product_option_values(data["product"])
    variants = product.get("variants") or []
    images = product.get("images") or []
    raw_options = product.get("options") or []
    size_mode = effective_size_mode(title, use_standard_sizes)

    def mode(field):
        """返回变体指定字段的众数，并列时取先出现的值，缺失值按空字符串计。"""
        counts = Counter("" if v.get(field) is None else v[field] for v in variants)
        return counts.most_common(1)[0][0] if counts else ""

    price = mode("price")
    compare = mode("compare_at_price")
    price, compare = fill_missing_prices(price, compare)
    currency = network_utils.extract_currency(data) or str(currency or "").strip().upper()
    if not currency:
        currency = network_utils.detect_shop_currency_http(url)
    price, compare, currency = network_utils.prices_to_usd(price, compare, currency, project_dir=project_dir)
    images = sorted(images, key=lambda image: image.get("position") or 0)
    images_by_id = {image["id"]: normalize_url_dashes(image["src"]) for image in images
                    if image.get("id") is not None and image.get("src")}
    by_name = {canonical_option_name(option["name"]): option.get("values") or []
               for option in raw_options}
    dimensions = []
    color_urls = []
    color_option = next((option for option in raw_options if is_color_name(option.get("name"))), None)
    if color_option is not None:
        color_index = next(
            (index for index, option in enumerate(raw_options, 1) if option is color_option),
            1,
        )
        color_field = f"option{color_option.get('position') or color_index}"
        colors = {}
        for color in color_option.get("values") or []:
            colors[color] = next(
                (images_by_id[v["image_id"]] for v in variants
                 if v.get(color_field) == color and v.get("image_id") in images_by_id),
                "",
            )
        color_urls = list(colors.values())
        dimensions.append(OptionDimension("Color", colors))
    if "Size" in by_name:
        size_values = by_name["Size"]
        values = standardize_size_values(size_values) if size_mode == 'standard' else size_values
        dimensions.append(OptionDimension("Size", list(values)))
    dimensions.extend(OptionDimension(name, list(values)) for name, values in by_name.items()
                      if name and name not in ("Color", "Size") and values)
    gallery = [normalize_url_dashes(image["src"]) for image in images if image.get("src")]
    return Product(
        url=url,
        title=title,
        fennei=fennei,
        body_html=product.get("body_html"),
        price=price,
        compare_at_price=compare,
        images=filter_gallery_images(gallery, skip_positions, color_urls),
        options=dimensions,
        option_counts={name: len(values) for name, values in by_name.items()},
        currency=currency,
        size_mode=size_mode if "Size" in by_name else "",
        description_image_mode="keep" if keep_description_images else "remove",
        description_table_mode="keep" if keep_description_tables else "remove",
        description_ul_mode="on" if description_to_ul else "off",
        md5=md5,
    )


def parse_product(data, **kwargs):
    """解析 Shopify 商品并返回汇总字典，供需要字典格式的调用方使用。"""
    return parse_product_object(data, **kwargs).to_dict()
