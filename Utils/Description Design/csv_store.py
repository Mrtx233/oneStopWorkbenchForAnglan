# -*- coding: utf-8 -*-
"""CSV 商品描述的读写层（独立实现，不依赖其它项目）。

设计约定：
- 用 csv.reader / csv.writer 解析与写出，支持带引号、逗号、换行的单元格。
- 保留原始表头、行序、列数，以及 UTF-8 BOM 与换行符风格（CRLF / LF）。
- 读取与写回之间只修改 Description 列的单元格，其余单元格逐格原样保留。
- 写出时由 Python 直接写盘，避免浏览器下载或编码转换损坏内容。
"""

import csv
import io
import re
from datetime import datetime
from pathlib import Path

# 自动识别描述列 / 名称列 / ID 列的候选表头（大小写与首尾空白不敏感）
DESC_COLUMN_CANDIDATES = ("Description", "description", "body_html", "商品描述", "描述")
NAME_COLUMN_CANDIDATES = ("Name", "name", "title", "商品名称", "标题")
ID_COLUMN_CANDIDATES = ("ID", "id", "SKU", "sku", "Handle", "handle", "md5", "商品编号")
# WooCommerce 中只有 variable / simple 类型才有 Description；variation 描述继承自父商品。
TYPE_COLUMN_CANDIDATES = ("Type", "type", "商品类型")


class CsvTable:
    """一张 CSV 表：表头 + 数据行 + 原始文件风格信息。"""

    def __init__(self, header, rows, *, newline="\r\n", has_bom=True, path=""):
        self.header = list(header or [])
        self.rows = [list(r) for r in (rows or [])]
        self.newline = newline
        self.has_bom = bool(has_bom)
        self.path = str(path or "")

    @property
    def width(self):
        return len(self.header)

    def find_column(self, candidates):
        """按候选名匹配列索引；找不到返回 -1。"""
        lowered = [str(c).strip().lower() for c in self.header]
        for cand in candidates:
            key = cand.strip().lower()
            if key in lowered:
                return lowered.index(key)
        return -1

    def cell(self, row, index):
        if index < 0 or index >= len(row):
            return ""
        return str(row[index] or "")

    def set_cell(self, row, index, value):
        while len(row) <= index:
            row.append("")
        row[index] = value

    def edited_filename(self, suffix="_edited"):
        base = Path(self.path).stem if self.path else "description"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return f"{base}{suffix}_{stamp}.csv"


def detect_newline(raw_bytes):
    """检测文件主换行风格；没有换行时默认 CRLF。"""
    if b"\r\n" in raw_bytes:
        return "\r\n"
    if b"\n" in raw_bytes:
        return "\n"
    return "\r\n"


def decode_csv_bytes(raw_bytes):
    """按 UTF-8（含 BOM）解码；失败时依次尝试常见中文编码。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            return text, enc in ("utf-8-sig", "utf-8"), enc
        except UnicodeDecodeError:
            continue
    raise UnicodeDecodeError("utf-8", raw_bytes, 0, 1, "无法识别 CSV 文件编码")


def read_csv(path):
    """读取 CSV，返回 CsvTable。空文件或无表头时抛 ValueError。"""
    raw = Path(path).read_bytes()
    text, utf8, encoding = decode_csv_bytes(raw)
    newline = detect_newline(raw)
    reader = csv.reader(io.StringIO(text, newline=""))
    records = list(reader)
    if not records or not any(str(c).strip() for c in records[0]):
        raise ValueError("CSV 文件为空或缺少表头")
    header = records[0]
    rows = records[1:]
    return CsvTable(
        header, rows,
        newline=newline,
        has_bom=utf8 and raw.startswith(b"\xef\xbb\xbf"),
        path=str(path),
    )


def serialize_csv(table):
    """把 CsvTable 序列化为字节串（保持 BOM 与换行符风格）。"""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator=table.newline)
    writer.writerow(table.header)
    writer.writerows(table.rows)
    text = buf.getvalue()
    encoding = "utf-8-sig" if table.has_bom else "utf-8"
    return text.encode(encoding)


def write_csv(path, table):
    """把 CsvTable 写出到指定路径。"""
    Path(path).write_bytes(serialize_csv(table))


def safe_filename(name):
    """清理文件名中的非法字符，供默认导出名使用。"""
    return re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(name or "")).strip() or "description"
