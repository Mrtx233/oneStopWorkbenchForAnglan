"""按分类或指定份数切分商品表，并按每份的标识集合筛选商品记录。"""
import csv
import json
import re
from pathlib import Path

from . import config


def _detect_encoding(path):
    """试读 CSV 文件开头，按 UTF-8（兼容 BOM）、GBK、Latin-1 的顺序选择可解码的编码。"""
    for enc in ("utf-8-sig", "gbk", "latin-1"):
        try:
            with open(path, encoding=enc, newline="") as f:
                f.read(2048)
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8-sig"


def _parse_price(value):
    """去掉价格中的千位逗号和常见货币符号后转为浮点数，空值或解析失败时返回 None。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    text = text.replace(",", "").replace("$", "").replace("￥", "").replace("¥", "").strip()
    try:
        return float(text)
    except ValueError:
        return None


def _price_sort_key(value):
    """生成价格升序排序键，将无法解析的价格排在最后。"""
    price = _parse_price(value)
    return (price is None, price if price is not None else 0.0)


def sanitize_sheet_name(text):
    """替换分类名中的文件名禁用字符，整理空白并移除末尾句点，结果为空时使用“未命名”。"""
    if text is None:
        text = ""
    text = str(text).strip()
    text = re.sub(r'[\\/:*?"<>|]', "_", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"[\x00-\x1f]", "", text)
    text = text.rstrip(". ")
    return text if text else "未命名"


def _read_csv(path):
    """探测编码并读取 CSV 的表头和数据行，空文件返回 (None, [])。"""
    encoding = _detect_encoding(path)
    with open(path, encoding=encoding, newline="") as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration:
            return None, []
        rows = list(reader)
    return header, rows


def _available_output_paths(paths, overwrite):
    """为关联文件选择统一且未被占用的名称后缀，允许覆盖时直接返回原路径。"""
    paths = tuple(Path(path) for path in paths)
    if overwrite:
        return paths
    index = 0
    while True:
        suffix = "" if index == 0 else ("_新" if index == 1 else f"_新{index}")
        candidates = tuple(path.with_stem(path.stem + suffix) for path in paths)
        if not any(path.exists() for path in candidates):
            return candidates
        index += 1


def _write_csv(path, header, rows, overwrite=True):
    """以 UTF-8 写入表头和切分行，禁止覆盖时若文件已存在则抛出 FileExistsError。"""
    with open(path, "w" if overwrite else "x", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerows(rows)


def _bucket_by_product(groups, price_index, parts, md5_index):
    """按分类把连续且 MD5 相同的行合为商品块，返回每份的行列表和标识集合。

    指定价格列时按块内首行价格在分类内升序排序。轮询计数跨分类累加，块内行保持原顺序。
    """
    buckets = [[] for _ in range(parts)]
    buckets_md5 = [set() for _ in range(parts)]
    counter = 0
    for rows in groups.values():
        blocks = []
        for r in rows:
            if blocks and blocks[-1][0] == _row_md5(r, md5_index):
                blocks[-1][1].append(r)
            else:
                blocks.append([_row_md5(r, md5_index), [r]])
        if price_index is not None:
            blocks.sort(key=lambda b: _price_sort_key(b[1][0][price_index]))
        for md5, block_rows in blocks:
            k = counter % parts
            counter += 1
            buckets[k].extend(block_rows)
            buckets_md5[k].add(md5)
    return list(zip(buckets, buckets_md5))


def _row_md5(row, md5_index):
    """读取并去除商品标识首尾的空白，列缺失或行过短时返回空字符串。"""
    return row[md5_index].strip() if md5_index is not None and md5_index < len(row) else ""


def split_by_title(csv_path, parts, title_col=config.DEFAULT_TITLE_COL,
                   price_col=config.DEFAULT_PRICE_COL, overwrite=True, log=print):
    """将各分类的商品块轮流写入指定份数的 CSV，返回切分统计、标识集合和配套文件路径。

    缺少 MD5 列时按分类分别从第一份开始逐行分配。文件为空或缺少分类列时返回 None。
    """
    csv_path = Path(csv_path)
    parts = max(1, int(parts))

    header, rows = _read_csv(csv_path)
    if header is None:
        log(f"[跳过] 空文件：{csv_path.name}")
        return None
    if title_col not in header:
        log(f"[跳过] 缺少「{title_col}」列：{csv_path.name}")
        return None

    ti = header.index(title_col)
    has_price = price_col in header
    if not has_price:
        log(f"[提示] 缺少「{price_col}」列，商品块保持原顺序：{csv_path.name}")
    pi = header.index(price_col) if has_price else None
    has_md5 = config.MD5_COL in header
    md5_index = header.index(config.MD5_COL) if has_md5 else None

    groups = {}
    for r in rows:
        groups.setdefault(r[ti], []).append(r)

    if not has_md5:
        buckets = [[] for _ in range(parts)]
        buckets_md5 = [set() for _ in range(parts)]
        for g in groups.values():
            for i, r in enumerate(g):
                buckets[i % parts].append(r)
        pairs = list(zip(buckets, buckets_md5))
    else:
        pairs = _bucket_by_product(groups, pi, parts, md5_index)

    stem = csv_path.stem
    outdir = csv_path.parent
    outputs = []
    md5_sets = {}
    json_targets = {}
    for k, (bucket, md5_set) in enumerate(pairs, 1):
        part_name = f"{stem}_{k}"
        part_folder = outdir / part_name
        csv_dir = part_folder / "CSV"
        json_dir = part_folder / "JSON" / "Data Analysis"
        csv_dir.mkdir(parents=True, exist_ok=True)
        json_dir.mkdir(parents=True, exist_ok=True)
        out_path, json_path = _available_output_paths(
            (csv_dir / f"{part_name}.csv", json_dir / f"{part_name}.json"), overwrite)
        _write_csv(out_path, header, bucket, overwrite=overwrite)
        outputs.append(out_path)
        md5_sets[str(out_path)] = md5_set
        json_targets[str(out_path)] = json_path
        log(f"[完成] {out_path.name} -> {len(bucket)} 行 / {len(md5_set)} 个商品")

    log(f"[完成] {csv_path.name}：共 {len(rows)} 行 / {len(groups)} 组，拆分 {parts} 份")
    return {
        "file": csv_path,
        "total": len(rows),
        "groups": len(groups),
        "parts": parts,
        "outputs": outputs,
        "md5_sets": md5_sets,
        "json_targets": json_targets,
    }


def split_by_title_each(csv_path, title_col=config.DEFAULT_TITLE_COL,
                        overwrite=True, log=print):
    """为每个分类单独写出一张 CSV，保留组内顺序并返回统计及配套 JSON 路径。

    分类名清洗后重名时追加序号。文件为空或缺少分类列时返回 None。
    """
    csv_path = Path(csv_path)

    header, rows = _read_csv(csv_path)
    if header is None:
        log(f"[跳过] 空文件：{csv_path.name}")
        return None
    if title_col not in header:
        log(f"[跳过] 缺少「{title_col}」列：{csv_path.name}")
        return None

    ti = header.index(title_col)
    has_md5 = config.MD5_COL in header
    md5_index = header.index(config.MD5_COL) if has_md5 else None

    groups = {}
    for r in rows:
        groups.setdefault(r[ti], []).append(r)

    stem = csv_path.stem
    outdir = csv_path.parent
    out_folder = outdir / f"{stem}{config.EACH_DIR_SUFFIX}"
    out_folder.mkdir(exist_ok=True)

    outputs = []
    md5_sets = {}
    json_targets = {}
    used_names = {}
    for title, group in groups.items():
        name = sanitize_sheet_name(title)
        count = used_names.get(name, 0)
        used_names[name] = count + 1
        if count:
            name = f"{name}_{count + 1}"
        cat_folder = out_folder / name
        csv_dir = cat_folder / "CSV"
        json_dir = cat_folder / "JSON" / "Data Analysis"
        csv_dir.mkdir(parents=True, exist_ok=True)
        json_dir.mkdir(parents=True, exist_ok=True)
        out_path, json_path = _available_output_paths(
            (csv_dir / f"{name}.csv", json_dir / f"{name}.json"), overwrite)
        _write_csv(out_path, header, group, overwrite=overwrite)
        outputs.append(out_path)
        md5_set = {_row_md5(r, md5_index) for r in group} if has_md5 else set()
        md5_sets[str(out_path)] = md5_set
        json_targets[str(out_path)] = json_path
        log(f"[完成] {out_path.name} -> {len(group)} 行")

    log(f"[完成] {csv_path.name}：共 {len(rows)} 行 / {len(groups)} 个 title，已按 title 各写一个文件")
    return {
        "file": csv_path,
        "total": len(rows),
        "groups": len(groups),
        "parts": len(groups),
        "outputs": outputs,
        "md5_sets": md5_sets,
        "json_targets": json_targets,
    }


def load_json_products(json_path):
    """将单个商品字典或数组中的字典整理为列表，文件缺失、读取失败或 JSON 语法错误时返回 None。"""
    json_path = Path(json_path)
    if not json_path.is_file():
        return None
    try:
        with open(json_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        return [data]
    return []


def split_json_by_md5(products, md5_sets, json_targets=None, overwrite=True, log=print):
    """按每份 CSV 的 MD5 集合筛选商品并写入配套 JSON，返回各文件路径和商品数。

    同一标识取首条商品记录。写入前校验所有必需标识，缺失时抛出 ValueError。
    """
    json_targets = json_targets or {}

    by_md5 = {}
    for prod in products:
        md5 = str(prod.get("md5") or "").strip()
        if md5:
            by_md5.setdefault(md5, prod)

    required = set().union(*md5_sets.values())
    missing = required.difference(by_md5)
    if missing:
        raise ValueError(f'对应 JSON 缺少 {len(missing)} 个商品 md5，请重新运行阶段三生成配套 CSV 和 JSON')

    written = []
    for csv_path, md5_set in md5_sets.items():
        csv_path = Path(csv_path)
        target = json_targets.get(str(csv_path))
        if target is None:
            target, = _available_output_paths((csv_path.with_suffix(".json"),), overwrite)
        json_path = Path(target)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        matched = [by_md5[m] for m in md5_set if m in by_md5]
        with open(json_path, "w" if overwrite else "x", encoding="utf-8") as f:
            json.dump(matched, f, ensure_ascii=False, indent=2)
        written.append((json_path, len(matched)))
        log(f"[完成] {json_path.name} -> {len(matched)} 个商品")
    return written
