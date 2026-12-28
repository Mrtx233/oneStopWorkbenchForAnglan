# -*- coding: utf-8 -*-
"""统一文档模型：JSON 商品汇总与 WooCommerce CSV 的适配层。

主界面只通过本模块的方法读取与写回描述，打开文件时按后缀自动选择：
- `.json` → JsonDocument：顶层为商品记录数组，编辑 `body_html` 字段；
- `.csv`  → CsvDocument：WooCommerce 商品表，编辑描述列（默认 `Description`），
  且只有 `Type` 为 variable / simple 的行才允许编辑与批量处理。

除界面层外不依赖 tkinter，便于单独测试。
"""

import json
from datetime import datetime
from pathlib import Path

from batch_delete import is_target_type
from csv_store import (
    DESC_COLUMN_CANDIDATES, ID_COLUMN_CANDIDATES, NAME_COLUMN_CANDIDATES,
    TYPE_COLUMN_CANDIDATES, read_csv, safe_filename, write_csv,
)
from html_format import normalize_html
from product_attributes import attribute_columns, option_attribute_pairs


class DocumentError(Exception):
    """读取文件失败或格式不符合约定。"""


def export_stem(path, fallback="description"):
    """导出默认文件名的主体：原文件名 + `_edited_`。"""
    base = Path(path).stem if path else fallback
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{base or fallback}_edited_{stamp}"


class JsonDocument:
    """V2 采集汇总 JSON（商品记录对象数组）。"""

    kind = "json"
    kind_label = "JSON"
    export_extension = ".json"
    export_filetype_label = "JSON 文件"

    def __init__(self, rows, path):
        self.rows = rows
        self.path = str(path or "")

    @classmethod
    def load(cls, path):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                data = json.load(f)
        except Exception as e:
            raise DocumentError(str(e))
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise DocumentError("JSON 格式不对：应为商品记录列表（对象数组）")
        if not data:
            raise DocumentError("JSON 中没有商品记录")
        return cls(data, path)

    # ---- 行与描述列 ----
    @property
    def row_count(self):
        return len(self.rows)

    @property
    def desc_columns(self):
        return ["body_html"]

    @property
    def desc_column(self):
        return "body_html"

    def set_desc_column(self, label):
        """JSON 固定编辑 `body_html`，忽略切换。"""
        return False

    @property
    def has_desc_column(self):
        return True

    @property
    def restrict_by_type(self):
        return False

    @property
    def has_type_column(self):
        return False

    # ---- 字段访问 ----
    def desc(self, i):
        return str(self.rows[i].get("body_html") or "")

    def set_desc(self, i, value):
        self.rows[i]["body_html"] = value
        return True

    def title(self, i):
        return str(self.rows[i].get("title") or "")

    def ident(self, i):
        r = self.rows[i]
        md5 = str(r.get("md5") or "").strip()
        if md5:
            return md5[:8]
        url = str(r.get("url") or "").strip()
        return url.rstrip("/").rsplit("/", 1)[-1] if url else ""

    def display_ident(self, i):
        return self.ident(i) or "(无 ID)"

    def search_haystack(self, i):
        r = self.rows[i]
        return " ".join((
            self.title(i), str(r.get("url") or ""),
            str(r.get("fennei") or ""), str(r.get("md5") or ""),
        )).lower()

    # ---- 类型规则（JSON 全部可编辑）----
    def row_type(self, i):
        return ""

    def is_target_row(self, i):
        return True

    def editable(self, i):
        return True

    def target_indices(self):
        return list(range(len(self.rows)))

    def batch_block_reason(self):
        return None

    # ---- 一键添加属性：来自 options ----
    def attribute_check(self):
        return True, ""

    def attribute_pairs(self, i):
        return option_attribute_pairs(self.rows[i].get("options"))

    # ---- 提示与统计 ----
    def open_warnings(self):
        return []

    def stat_text(self):
        with_desc = sum(1 for r in self.rows if str(r.get("body_html") or "").strip())
        missing_body = sum(1 for r in self.rows if "body_html" not in r)
        extra = f" · 缺 body_html {missing_body} 条" if missing_body else ""
        return f"共 {len(self.rows)} 条 · 有描述 {with_desc} 条{extra}"

    def insert_scope_hint(self):
        return "将追加到全部商品描述末尾（已含该内容的自动跳过）"

    # ---- 导出 ----
    def export_name(self):
        return export_stem(self.path, "description") + ".json"

    def normalize_for_export(self):
        # 统一规整所有非空 body_html 为紧凑单行 HTML，消除历史遗留的换行/Tab 缩进。
        for row in self.rows:
            raw = row.get("body_html")
            if isinstance(raw, str) and raw.strip():
                row["body_html"] = normalize_html(raw)

    def save_export(self, path):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(self.rows, f, ensure_ascii=False, indent=2)


class CsvDocument:
    """WooCommerce 商品 CSV，只修改描述列中 variable / simple 行的内容。"""

    kind = "csv"
    kind_label = "CSV"
    export_extension = ".csv"
    export_filetype_label = "CSV 文件"

    def __init__(self, table):
        self.table = table
        self.path = table.path
        self.desc_idx = table.find_column(DESC_COLUMN_CANDIDATES)
        self.name_idx = table.find_column(NAME_COLUMN_CANDIDATES)
        self.id_idx = table.find_column(ID_COLUMN_CANDIDATES)
        self.type_idx = table.find_column(TYPE_COLUMN_CANDIDATES)
        self._attr_cols = attribute_columns(table.header)

    @classmethod
    def load(cls, path):
        try:
            table = read_csv(path)
        except Exception as e:
            raise DocumentError(str(e))
        return cls(table)

    # ---- 行与描述列 ----
    @property
    def row_count(self):
        return len(self.table.rows)

    @property
    def desc_columns(self):
        return list(self.table.header)

    @property
    def desc_column(self):
        return self.table.header[self.desc_idx] if self.desc_idx >= 0 else ""

    def set_desc_column(self, label):
        if label not in self.table.header:
            return False
        self.desc_idx = self.table.header.index(label)
        return True

    @property
    def has_desc_column(self):
        return self.desc_idx >= 0

    @property
    def restrict_by_type(self):
        return self.type_idx >= 0

    @property
    def has_type_column(self):
        return self.type_idx >= 0

    # ---- 字段访问 ----
    def desc(self, i):
        if self.desc_idx < 0:
            return ""
        return self.table.cell(self.table.rows[i], self.desc_idx)

    def set_desc(self, i, value):
        if self.desc_idx < 0:
            return False
        self.table.set_cell(self.table.rows[i], self.desc_idx, value)
        return True

    def title(self, i):
        if self.name_idx < 0:
            return ""
        return self.table.cell(self.table.rows[i], self.name_idx)

    def ident(self, i):
        val = self.table.cell(self.table.rows[i], self.id_idx) if self.id_idx >= 0 else ""
        if val.strip():
            return val.strip()[:16]
        return f"#{i + 1}"

    def display_ident(self, i):
        return self.ident(i)

    def search_haystack(self, i):
        return " ".join((self.title(i), self.ident(i), self.desc(i))).lower()

    # ---- 类型规则：只有 variable / simple 行可编辑与批量处理 ----
    def row_type(self, i):
        if self.type_idx < 0:
            return ""
        return self.table.cell(self.table.rows[i], self.type_idx).strip()

    def is_target_row(self, i):
        return self.type_idx >= 0 and is_target_type(self.row_type(i))

    def editable(self, i):
        """缺 Type 列时无法区分类型，沿用原行为允许手动编辑单行；有 Type 列则严格限制。"""
        return self.type_idx < 0 or self.is_target_row(i)

    def target_indices(self):
        return [i for i in range(self.row_count) if self.is_target_row(i)]

    def batch_block_reason(self):
        if self.type_idx < 0:
            return ("CSV 中未找到 Type 列，无法确定 variable / simple 行；\n"
                    "为避免给 variation 行误加 Description，此操作已取消。")
        return None

    # ---- 一键添加属性：来自 Name / Attribute N 列 ----
    def attribute_check(self):
        if not self._attr_cols:
            return False, ("未找到 Attribute N name / Attribute N value(s) 列；"
                           "该按钮需要 WooCommerce 属性列。")
        return True, ""

    def attribute_pairs(self, i):
        row = self.table.rows[i]
        return [(self.table.cell(row, ni), self.table.cell(row, vi))
                for ni, vi in self._attr_cols]

    # ---- 提示与统计 ----
    def open_warnings(self):
        out = []
        if self.desc_idx < 0:
            out.append(("缺少描述列",
                        "未自动找到 Description 列，请在顶部「描述列」下拉框手动选择。", "error"))
        if self.type_idx < 0:
            out.append(("缺少 Type 列",
                        "未找到 Type 列，无法确定 variable / simple 行；\n"
                        "批量新增、一键添加属性、检查相同描述将被禁用，以避免给 variation 行误加描述。",
                        "warning"))
        return out

    def stat_text(self):
        with_desc = sum(1 for i in range(self.row_count) if self.desc(i).strip())
        target = len(self.target_indices()) if self.type_idx >= 0 else "—"
        return (f"共 {self.row_count} 行 · {self.table.width} 列 · "
                f"有描述 {with_desc} 行 · variable/simple {target} 行")

    def insert_scope_hint(self):
        return ("仅追加到 Type 为 variable / simple 的商品描述末尾"
                "（已含该内容的自动跳过；variation 等不添加）")

    # ---- 导出 ----
    def export_name(self):
        return safe_filename(self.table.edited_filename())

    def normalize_for_export(self):
        # 只规整 variable / simple 行的非空描述；其余列、行序以及非目标行完全不动。
        for i in self.target_indices():
            raw = self.desc(i)
            if raw.strip():
                self.set_desc(i, normalize_html(raw))

    def save_export(self, path):
        write_csv(path, self.table)


def load_document(path):
    """按文件后缀加载为 JsonDocument 或 CsvDocument；不支持的类型抛 DocumentError。"""
    ext = Path(path).suffix.lower()
    if ext == ".json":
        return JsonDocument.load(path)
    if ext == ".csv":
        return CsvDocument.load(path)
    raise DocumentError(f"不支持的文件类型：{ext or '未知'}（仅支持 .json 与 .csv）")
