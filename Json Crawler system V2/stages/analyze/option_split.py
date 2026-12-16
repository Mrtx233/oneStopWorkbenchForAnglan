"""只把 Color 按上限切段拆行；拆出的商品只保留自身颜色图。"""
import hashlib
import json

from . import config, product_parser

is_color_name = product_parser.is_color_name
COLOR_NAMES = getattr(product_parser, "COLOR_NAMES", {"color", "colour", "colors", "colours", "颜色"})
SIZE_NAMES = getattr(product_parser, "SIZE_NAMES", {"size", "sizes", "尺寸"})


def expand_selected_names(selected_options):
    """规范所选维度名并补齐颜色和尺码别名，返回忽略大小写的名称集合。"""
    selected = {product_parser.canonical_option_name(name).casefold() for name in (selected_options or [])}
    if selected & COLOR_NAMES:
        selected |= COLOR_NAMES
    if selected & SIZE_NAMES:
        selected |= SIZE_NAMES
    return selected


def select_option_names(selected_options, observed_names, include_other=False):
    """按需追加实际出现的其他维度，将 Type 映射为 Style，保持颜色和尺码的勾选状态。"""
    selected = list(selected_options)
    if include_other:
        primary = COLOR_NAMES | SIZE_NAMES
        chosen = {product_parser.canonical_option_name(name).casefold() for name in selected}
        for name in observed_names:
            canonical = product_parser.canonical_option_name(name)
            key = canonical.casefold()
            output_name = 'Style' if key == 'type' else canonical
            output_key = output_name.casefold()
            if output_key and output_key not in primary and output_key not in chosen:
                selected.append(output_name)
                chosen.add(output_key)
    return selected


def chunk_values(values, limit):
    """按上限顺序切分取值，未设上限时保留整列，空列表也返回一个空块。"""
    values = list(values or [])
    if not limit:
        return [values]
    return [values[i:i + limit] for i in range(0, len(values), limit)] or [[]]


def option_limit_sets(options, option_limits=None):
    """仅按颜色上限拆分选项组，每组保留完整的其他维度，没有颜色时返回原选项组。"""
    limits = product_parser.normalize_option_limits(option_limits)
    color = next((opt for opt in options if is_color_name(opt.get("name"))), None)
    others = [opt for opt in options if opt is not color]
    if color is None:
        return [list(options)]
    sets = []
    for chunk in chunk_values(color.get("values"), limits.get("color") or limits.get("colour")):
        sets.append([dict(color, name="Color", values=chunk), *[dict(opt) for opt in others]])
    return sets


def restrict_product(product, chunk):
    """复制商品，只保留当前分组的颜色取值和对应图片映射，并重新清洗选项。"""
    product = product_parser.clean_product_option_values(product)
    cloned = dict(product)
    wanted = {opt["name"]: list(opt.get("values") or []) for opt in chunk}
    color_allow = next((vals for name, vals in wanted.items() if is_color_name(name)), None)
    new_options = []
    for entry in product.get("options") or []:
        if not isinstance(entry, dict):
            new_options.append(entry)
            continue
        slim = {}
        for name, values in entry.items():
            allow = wanted.get(name)
            if allow is None and is_color_name(name):
                allow = color_allow
            if allow is None or not is_color_name(name):
                slim[name] = values
            elif isinstance(values, dict):
                slim["Color"] = {key: val for key, val in values.items() if key in allow}
            else:
                slim["Color"] = [val for val in values if val in allow]
        new_options.append(slim)
    cloned["options"] = new_options
    return product_parser.clean_product_option_values(cloned)


def color_product_md5(product, chunk):
    """用来源商品标识和排序后的颜色值生成稳定的 MD5，使颜色顺序、价格和图片变化不影响标识。"""
    source = str(product.get("md5") or "").strip() or product["url"]
    colors = next(opt["values"] for opt in chunk if is_color_name(opt["name"]))
    payload = json.dumps(
        ["color-product-v1", source, sorted(str(value) for value in colors)],
        ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.md5(payload.encode("utf-8")).hexdigest()


def drop_gallery_images(selected_options, options, split_by_color, color_images_only):
    """判断是否省略相册补图。拆成多个颜色组时始终省略，否则仅在启用纯颜色图且选中颜色时省略。"""
    if split_by_color:
        return True
    if not color_images_only:
        return False
    has_color = any(is_color_name(opt.get("name")) for opt in options)
    if not has_color:
        return False
    if selected_options is None:
        return True
    return bool(expand_selected_names(selected_options) & COLOR_NAMES)


def parse_product_rows(data, selected_options=None, option_limits=None, color_images_only=False,
                       output_products=None, gallery_image_limit=4):
    """按所选维度和颜色上限生成商品行，为拆出的颜色组分别派生标识和图片列表。

    整件商品的所有分组解析成功后，才将配套记录追加到 output_products。
    """
    product = data.get("product", data)
    options = product_parser.get_sorted_options(product, skip_options=config.SKIP_OPTIONS)
    if selected_options is not None:
        selected = expand_selected_names(selected_options)
        options = [opt for opt in options if opt["name"].strip().casefold() in selected]
    rows, products = [], []
    chunks = option_limit_sets(options, option_limits)
    split_by_color = len(chunks) > 1
    drop_gallery = drop_gallery_images(selected_options, options, split_by_color, color_images_only)
    for chunk in chunks:
        sliced = restrict_product(product, chunk)
        if split_by_color:
            sliced["md5"] = color_product_md5(product, chunk)
        row = product_parser.parse_product(
            {"product": sliced}, selected_options=selected_options, option_limits=None,
            gallery_image_limit=gallery_image_limit,
        )
        if drop_gallery:
            sliced["images"] = product_parser.style_image_urls(row["styles1"])
            row["src_links"] = "#".join(sliced["images"])
        rows.append(row)
        products.append(sliced)
    if output_products is not None:
        output_products.extend(products)
    return rows
