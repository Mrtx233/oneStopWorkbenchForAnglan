"""读取域名商品链接并原子写入商品汇总。"""
import csv
import json
from common.atomic_io import replace_file
from common.product_model import Product
from app.url_utils import normalize_request_url
from . import config

LINK_HEADER = ("title", "url")


def read_targets(filepath):
    """按扩展名读取旧版 JSON 或 CSV，返回由分类标题、商品链接和 MD5 组成的三元组列表。"""
    return (read_targets_from_json(filepath) if str(filepath).lower().endswith(".json")
            else read_targets_from_csv(filepath))


def read_targets_from_csv(filepath):
    """读取 CSV 中的分类和商品链接，规范化网址并将缺失的 MD5 置为空串。

    只在首个非空行识别 title、url 表头，跳过缺列或链接为空的行。
    """
    targets = []
    with open(filepath, "r", encoding=config.CSV_ENCODING, newline="") as f:
        first_row = True
        for row in csv.reader(f):
            if not row or not any(str(cell).strip() for cell in row):
                continue
            if first_row:
                first_row = False
                if len(row) >= 2 and row[0].strip().lower() == LINK_HEADER[0] \
                        and row[1].strip().lower() == LINK_HEADER[1]:
                    continue
            if len(row) < 2:
                continue
            url = normalize_request_url(row[1])
            if url:
                md5 = str(row[2]).strip() if len(row) >= 3 else ""
                targets.append((str(row[0]).strip(), url, md5))
    return targets


def read_targets_from_json(filepath):
    """展开旧版 JSON 的分类链接列表，跳过元数据并用空字符串填充 MD5。"""
    targets = []
    with open(filepath, "r", encoding="utf-8") as f:
        raw = json.load(f)
    for key, value in raw.items():
        if key in ("domain", "generated_at", "link_count"):
            continue
        if not isinstance(value, list):
            continue
        title = str(key).strip()
        for link in value:
            url = normalize_request_url(link)
            if url:
                targets.append((title, url, ""))
    return targets


def save_json(data, output_path, *, keep_description_images=None, keep_description_tables=None,
              description_to_ul=None):
    """按描述保留策略整理单条商品或商品列表，写入临时文件后原子替换汇总 JSON。"""
    def prepared_record(record):
        """复用已有 Product 或从字典构造商品，按描述策略返回字典，其他类型原样返回。"""
        if isinstance(record, Product):
            return record.apply_policy(
                keep_description_images, keep_description_tables, description_to_ul,
            ).to_dict()
        if not isinstance(record, dict):
            return record
        return Product.from_dict(
            record, keep_images=keep_description_images,
            keep_tables=keep_description_tables,
            description_ul=description_to_ul,
        ).to_dict()

    payload = [prepared_record(record) for record in data] if isinstance(data, list) else prepared_record(data)
    def _write(path):
        """将整理好的数据以带缩进的 UTF-8 JSON 写入临时文件。"""
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)

    replace_file(output_path, _write, ".json")
