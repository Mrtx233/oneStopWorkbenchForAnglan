"""定义商品汇总记录和选项维度，统一处理采集、续采及分析时的字段清洗与校验。"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Union

from common.description_html import clean_body_html
from common.option_values import (
    COLOR_NAMES, SIZE_NAMES, canonical_option_name, clean_product_option_values,
    is_color_name, is_size_name,
)
from common.price_fallback import fill_missing_prices
from common.product_text import clean_category_name, clean_product_title
from app.url_utils import normalize_request_url

REQUIRED_FIELDS = (
    "url", "title", "fennei", "body_html", "price", "compare_at_price",
    "images", "option_counts", "options",
)
CORE_REQUIRED_FIELDS = tuple(name for name in REQUIRED_FIELDS
                             if name not in ("price", "compare_at_price"))
OPTIONAL_FIELDS = ("currency", "size_mode", "description_image_mode", "description_table_mode",
                   "description_ul_mode", "md5")
ALLOWED_FIELDS = REQUIRED_FIELDS + OPTIONAL_FIELDS

SIZE_MODES = ("standard", "original")
DESCRIPTION_IMAGE_MODES = ("keep", "remove")
DESCRIPTION_TABLE_MODES = ("keep", "remove")
DESCRIPTION_UL_MODES = ("on", "off")



class ProductDataError(ValueError):
    """商品记录结构不合法，无法构造商品对象。"""


def _as_text(value) -> str:
    """将字段值转为文本，None 对应空字符串。"""
    return "" if value is None else str(value)


def _as_price(value) -> str:
    """返回去除首尾空白的价格文本。"""
    return _as_text(value).strip()


@dataclass
class OptionDimension:
    """一个选项维度：Color 是「颜色名→图片URL」映射，其余维度是取值列表。"""

    name: str
    values: Union[List, Dict[str, str]] = field(default_factory=list)

    def __post_init__(self):
        """整理维度名称和取值，将单个字符串视为一个选项，保留颜色到图片的映射。"""
        self.name = str(self.name or "").strip()
        if isinstance(self.values, dict):
            self.values = {_as_text(key): _as_text(image) for key, image in self.values.items()}
        elif isinstance(self.values, str):
            self.values = [self.values]
        else:
            self.values = [_as_text(value) for value in (self.values or [])]

    @property
    def count(self) -> int:
        """返回选项列表的长度或颜色映射中的键数。"""
        return len(self.values)

    def to_dict(self) -> Dict[str, Union[List, Dict[str, str]]]:
        """用维度名作为唯一键，返回包含选项列表或颜色映射的字典。"""
        return {self.name: self.values if isinstance(self.values, dict) else list(self.values)}

    @classmethod
    def from_entry(cls, entry) -> "OptionDimension":
        """用非空字典的第一对键值构造维度，输入不合法时抛出 ProductDataError。"""
        if not isinstance(entry, dict) or not entry:
            raise ProductDataError(f"选项条目必须是单键字典：{entry!r}")
        name = next(iter(entry))
        return cls(name=name, values=entry[name])


def dimensions_from_options(options) -> List[OptionDimension]:
    """按原顺序展开选项字典中的所有维度，跳过非字典条目。"""
    dimensions: List[OptionDimension] = []
    for entry in options or []:
        if not isinstance(entry, dict):
            continue
        for name, values in entry.items():
            dimensions.append(OptionDimension(name=name, values=values))
    return dimensions


@dataclass
class Product:
    """一个商品的完整采集结果。"""

    url: str
    title: str
    fennei: str
    body_html: str
    price: str
    compare_at_price: str
    images: List[str] = field(default_factory=list)
    options: List[OptionDimension] = field(default_factory=list)
    option_counts: Dict[str, int] = field(default_factory=dict)
    currency: str = ""
    size_mode: str = ""
    description_image_mode: str = "remove"
    description_table_mode: str = "remove"
    description_ul_mode: str = "off"
    md5: str = ""

    def __post_init__(self):
        """规范商品字段，清洗选项和描述，互补价格并编码链接。

        清洗后校验链接和模式，校验失败时抛出 ProductDataError。数量表为空时从选项明细推算。
        """
        self.url = _as_text(self.url)
        self.title = clean_product_title(self.title)
        self.fennei = clean_category_name(self.fennei)
        self.body_html = _as_text(self.body_html)
        self.price = _as_price(self.price)
        self.compare_at_price = _as_price(self.compare_at_price)
        self.images = [_as_text(src) for src in (self.images or [])]
        self.options = [
            dimension if isinstance(dimension, OptionDimension) else OptionDimension.from_entry(dimension)
            for dimension in (self.options or [])
        ]
        self.option_counts = self._normalize_counts(self.option_counts)
        self.currency = _as_text(self.currency).strip().upper()
        self.size_mode = _as_text(self.size_mode).strip()
        self.description_image_mode = _as_text(self.description_image_mode).strip() or "remove"
        self.description_table_mode = _as_text(self.description_table_mode).strip() or "remove"
        self.description_ul_mode = _as_text(self.description_ul_mode).strip() or "off"
        self.md5 = _as_text(self.md5).strip()

        cleaned = clean_product_option_values(self.to_dict())
        self.options = dimensions_from_options(cleaned.get("options") or [])
        self.option_counts = self._normalize_counts(cleaned.get("option_counts") or {})
        self.images = [src for src in self.images if src]
        self.body_html = clean_body_html(
            cleaned.get("body_html"),
            keep_images=self.description_image_mode == "keep",
            keep_tables=self.description_table_mode == "keep",
            to_ul=self.description_ul_mode == "on",
        )
        self.price, self.compare_at_price = fill_missing_prices(
            cleaned.get("price"), cleaned.get("compare_at_price"))
        self.url = normalize_request_url(cleaned.get("url"))

        if not self.url:
            raise ProductDataError("商品 url 不能为空")
        if self.size_mode and self.size_mode not in SIZE_MODES:
            raise ProductDataError(f"未知尺码模式：{self.size_mode}")
        if self.description_image_mode not in DESCRIPTION_IMAGE_MODES:
            raise ProductDataError(f"未知描述图片模式：{self.description_image_mode}")
        if self.description_table_mode not in DESCRIPTION_TABLE_MODES:
            raise ProductDataError(f"未知描述表格模式：{self.description_table_mode}")
        if self.description_ul_mode not in DESCRIPTION_UL_MODES:
            raise ProductDataError(f"未知描述列表模式：{self.description_ul_mode}")
        if not self.option_counts:
            self.option_counts = self.derived_option_counts()

    @staticmethod
    def _normalize_counts(counts) -> Dict[str, int]:
        """将维度名转为字符串、数量转为整数，忽略格式不符的计数。"""
        normalized: Dict[str, int] = {}
        if not isinstance(counts, dict):
            return normalized
        for name, count in counts.items():
            try:
                normalized[str(name)] = int(count)
            except (TypeError, ValueError):
                continue
        return normalized

    def derived_option_counts(self) -> Dict[str, int]:
        """按维度名称汇总当前商品的各维度取值数量。"""
        return {dimension.name: dimension.count for dimension in self.options}

    def to_dict(self) -> Dict[str, object]:
        """按汇总格式导出商品字段，始终写入描述图片模式，省略默认的表格删除模式。"""
        row: Dict[str, object] = {
            "url": self.url,
            "title": self.title,
            "fennei": self.fennei,
            "body_html": self.body_html,
            "price": self.price,
            "compare_at_price": self.compare_at_price,
            "images": list(self.images),
            "option_counts": dict(self.option_counts),
            "options": [dimension.to_dict() for dimension in self.options],
        }
        if self.currency:
            row["currency"] = self.currency
        if self.size_mode:
            row["size_mode"] = self.size_mode
        row["description_image_mode"] = self.description_image_mode
        if self.description_table_mode != "remove":
            row["description_table_mode"] = self.description_table_mode
        if self.description_ul_mode != "off":
            row["description_ul_mode"] = self.description_ul_mode
        if self.md5:
            row["md5"] = self.md5
        return row

    @classmethod
    def from_dict(cls, data, strict: bool = False, *, keep_images: Optional[bool] = None,
                  keep_tables: Optional[bool] = None,
                  description_ul: Optional[bool] = None) -> "Product":
        """从汇总记录创建商品，可在构造前进一步限制图片、表格并开启文本转列表。

        严格模式校验核心字段、未知键、链接、币种和模式。价格允许缺失，由构造过程补齐。
        """
        if not isinstance(data, dict):
            raise ProductDataError(f"商品记录必须是字典：{type(data).__name__}")
        if strict:
            missing = [name for name in CORE_REQUIRED_FIELDS if name not in data]
            if missing:
                raise ProductDataError(f"缺少必需字段：{', '.join(missing)}")
            unknown = [name for name in data if name not in ALLOWED_FIELDS]
            if unknown:
                raise ProductDataError(f"存在未知字段：{', '.join(unknown)}")
            if not isinstance(data.get("url"), str) or not data["url"]:
                raise ProductDataError("url 必须是非空字符串")
            if not isinstance(data.get("currency", ""), str):
                raise ProductDataError("currency 必须是字符串")
            if data.get("size_mode", "standard") not in SIZE_MODES:
                raise ProductDataError(f"未知尺码模式：{data.get('size_mode')}")
            if data.get("description_image_mode", "remove") not in DESCRIPTION_IMAGE_MODES:
                raise ProductDataError(
                    f"未知描述图片模式：{data.get('description_image_mode')}")
            if data.get("description_table_mode", "remove") not in DESCRIPTION_TABLE_MODES:
                raise ProductDataError(
                    f"未知描述表格模式：{data.get('description_table_mode')}")
            if data.get("description_ul_mode", "off") not in DESCRIPTION_UL_MODES:
                raise ProductDataError(
                    f"未知描述列表模式：{data.get('description_ul_mode')}")
        image_mode = _as_text(data.get("description_image_mode", "remove")).strip() or "remove"
        table_mode = _as_text(data.get("description_table_mode", "remove")).strip() or "remove"
        ul_mode = _as_text(data.get("description_ul_mode", "off")).strip() or "off"
        if keep_images is not None and not keep_images and image_mode == "keep":
            image_mode = "remove"
        if keep_tables is not None and not keep_tables and table_mode == "keep":
            table_mode = "remove"
        if description_ul and ul_mode != "on":
            ul_mode = "on"
        return cls(
            url=data.get("url", ""),
            title=data.get("title", ""),
            fennei=data.get("fennei", ""),
            body_html=data.get("body_html", ""),
            price=data.get("price", ""),
            compare_at_price=data.get("compare_at_price", ""),
            images=data.get("images") or [],
            options=dimensions_from_options(data.get("options")),
            option_counts=data.get("option_counts") or {},
            currency=data.get("currency", ""),
            size_mode=data.get("size_mode", ""),
            description_image_mode=image_mode,
            description_table_mode=table_mode,
            description_ul_mode=ul_mode,
            md5=data.get("md5", ""),
        )

    def apply_policy(self, keep_images: Optional[bool] = None,
                     keep_tables: Optional[bool] = None,
                     description_ul: Optional[bool] = None) -> "Product":
        """按更严格的图片或表格策略生成新商品，并按需把描述文本转成无序列表。

        无需变更内容时返回原对象；已删除的内容无法恢复，已转成的列表也不还原。
        """
        data = None
        if keep_images is not None:
            keep = bool(keep_images)
            if keep != (self.description_image_mode == "keep") and not keep:
                if data is None:
                    data = self.to_dict()
                data["description_image_mode"] = "remove"
        if keep_tables is not None:
            keep = bool(keep_tables)
            if keep != (self.description_table_mode == "keep") and not keep:
                if data is None:
                    data = self.to_dict()
                data["description_table_mode"] = "remove"
        if description_ul is not None:
            if bool(description_ul) and self.description_ul_mode != "on":
                if data is None:
                    data = self.to_dict()
                data["description_ul_mode"] = "on"
        if data is None:
            return self
        return Product.from_dict(data)
