"""定义链接采集配置、浏览器选项、重试间隔（秒）和文件格式。"""
from dataclasses import dataclass, field
from typing import List, Optional
from app.constants import PROXY_SERVER

MAX_RETRIES = 3
RETRY_DELAY = 2.0
PAGE_SETTLE_WAIT = 0.35
CONTEXT_LOST_RETRY_DELAY = 0.8
JS_CONTEXT_LOST_DELAY = 0.6
JS_OTHER_ERROR_DELAY = 0.3
JS_DEFAULT_RETRIES = 2
PORT_RANGE = (9222, 9322)
BROWSER_START_RETRIES = 3
DISABLE_IMAGES = True
USE_INCOGNITO = True
LINK_INDEX_FILENAME = "links_index.csv"
LEGACY_LINK_INDEX_FILENAME = "links_index.json"
RECOVERY_MARK = "recovery"
DOMAIN_FILE_EXT = ".csv"
LEGACY_DOMAIN_FILE_EXT = ".json"
CSV_ENCODING = "utf-8-sig"


@dataclass
class CategoryItem:
    title: str
    url: str


@dataclass
class CollectConfig:
    categories: List[CategoryItem] = field(default_factory=list)
    output_dir: str = ""
    max_pages: int = 0
    xpath: str = ""
    proxy: Optional[str] = PROXY_SERVER
    port_range: tuple = PORT_RANGE
    disable_images: bool = DISABLE_IMAGES
    browser_path: Optional[str] = None

    def summary(self) -> str:
        """生成本次任务的参数摘要，包含分类数、页数限制、可选 XPath 和保存目录。返回多行文本供采集日志核对。"""
        lines = [
            f"共 {len(self.categories)} 个分类",
            f"最大页数: {self.max_pages if self.max_pages else '不限制'}",
        ]
        if self.xpath:
            lines.append(f"XPath: {self.xpath}")
        lines.append(f"保存目录: {self.output_dir}")
        lines.append("采集模式: 纯分页")
        return "\n".join(lines)
