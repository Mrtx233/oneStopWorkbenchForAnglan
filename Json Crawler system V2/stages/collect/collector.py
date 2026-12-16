"""解析分类列表，逐页提取并去重商品链接。"""
import json
import re
import threading
import time
from html import unescape
from typing import Callable, List, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.url_utils import normalize_request_url
from . import browser as browser_utils
from . import config, file_utils, logger

ContextLostError = browser_utils.ContextLostError

ProgressCallback = Callable[[int, int, str], None]
CountCallback = Callable[[int], None]


def parse_categories(text: str) -> List[config.CategoryItem]:
    """解析用户粘贴的分类文本，提取每行首个 HTTP(S) 网址并识别可选标题。跳过空行、注释行和无效行；无标题时以 URL 路径末段兜底，返回分类项列表。"""
    raw = (text or "").strip()
    if not raw:
        return []

    categories: List[config.CategoryItem] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue

        url_match = re.search(r"(https?://[^\s,\"\')\]]+)", line)
        if not url_match:
            continue
        raw_url = url_match.group(1)
        url = normalize_request_url(raw_url)

        title = ""
        url_start = url_match.start(1)
        key_match = re.search(r"[\"']([^\"']+)[\"']\s*:\s*\[", line[:url_start])
        if key_match:
            title = key_match.group(1).strip()
        if not title:
            title_part = line[:url_start].strip(" \t,(\"'")
            title = re.sub(r"[\",\)\]]+$", "", title_part).strip()

        if not title:
            title = urlparse(url).path.split("/")[-1]

        categories.append(config.CategoryItem(title=title, url=url))
    return categories


def build_page_url(base_url: str, page_num: int) -> str:
    """按 Shopify 的 page 参数构造指定页的分类网址。第 1 页保持归一化后的原网址，后续页保留既有查询参数并覆盖页码。"""
    base_url = normalize_request_url(base_url)
    if page_num <= 1:
        return base_url

    parsed = urlparse(base_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query["page"] = str(page_num)
    return urlunparse(parsed._replace(query=urlencode(query)))


def extract_product_links(html_text: str, base_url: str) -> List[str]:
    """从 HTML 的链接、Shopify 元数据和受限 handle 文本中提取商品链接。按 handle 保序去重，并统一生成当前域名下的绝对商品网址。"""
    base_parsed = urlparse(normalize_request_url(base_url))
    base = f"{base_parsed.scheme}://{base_parsed.netloc}"
    seen_handles = set()
    unique_handles: List[str] = []

    def add_handle(handle):
        """归一化商品 handle，并将非空且未出现过的值按发现顺序加入结果集合和列表。"""
        handle = normalize_request_url(handle).strip("/")
        if handle and handle not in seen_handles:
            seen_handles.add(handle)
            unique_handles.append(handle)

    href_pattern = r'href=["\'](?:https?://[^/"\']+)?(/products/[^"\'?#/]+)'
    for href in re.findall(href_pattern, html_text, re.IGNORECASE):
        add_handle(unescape(href).rstrip("/").split("/")[-1])

    meta_match = re.search(
        r"var\s+meta\s*=\s*(\{.+?\});\s*(?:\n|</script>)",
        html_text,
        re.DOTALL,
    )
    if meta_match:
        try:
            meta_data = json.loads(meta_match.group(1))
            for product in meta_data.get("products", []):
                add_handle(product.get("handle", ""))
        except (json.JSONDecodeError, TypeError, KeyError):
            pass

    for handle in re.findall(r'"handle"\s*:\s*"([^"]+)"', html_text):
        path_pattern = rf"/products/{re.escape(handle)}(?=[/?#\"'<>\s]|$)"
        if re.search(path_pattern, html_text, re.IGNORECASE):
            add_handle(handle)

    return [f"{base}/products/{handle}" for handle in unique_handles]


def extract_links_by_xpath(
    tab,
    xpath: str,
    stop_event: Optional[threading.Event] = None,
) -> List[str]:
    """提取 XPath 求值结果中的有效商品链接，仅接受 /products/<handle> 路径并移除查询与锚点。按规范化后的绝对网址去重；XPath 语法错误会抛出 ValueError。"""
    result = browser_utils.evaluate_xpath(tab, xpath, stop_event=stop_event)

    if isinstance(result, dict) and result.get("__xpath_error__"):
        raise ValueError(f"XPath 无效: {result['__xpath_error__']}")
    if not isinstance(result, list):
        return []

    base_parsed = urlparse(normalize_request_url(tab.url))
    base = f"{base_parsed.scheme}://{base_parsed.netloc}"
    seen = set()
    links: List[str] = []

    for raw in result:
        raw = normalize_request_url(raw)
        if not raw:
            continue
        if raw.startswith("/"):
            full = f"{base}{raw}"
        elif raw.startswith("http"):
            full = raw
        else:
            continue

        parsed = urlparse(full)
        match = re.match(r"^/products/([^/?#]+)", parsed.path, re.IGNORECASE)
        if not match:
            continue
        normalized = f"{base}/products/{match.group(1)}"
        if normalized not in seen:
            seen.add(normalized)
            links.append(normalized)

    return links


def collect_page_links(
    tab,
    stop_event: Optional[threading.Event] = None,
    xpath: str = "",
) -> List[str]:
    """等待当前页面稳定后，按配置使用 XPath 或 HTML 提取商品链接。等待期间收到停止请求或页面内容为空时返回空列表。"""
    if stop_event is not None:
        if stop_event.wait(config.PAGE_SETTLE_WAIT):
            return []
    else:
        time.sleep(config.PAGE_SETTLE_WAIT)

    if xpath:
        return extract_links_by_xpath(tab, xpath, stop_event=stop_event)

    html_text = browser_utils.get_outer_html(tab, stop_event=stop_event)
    if not html_text:
        return []
    return extract_product_links(html_text, tab.url)


class CollectorRunner:
    def __init__(
        self,
        cfg: config.CollectConfig,
        stop_event: Optional[threading.Event] = None,
        on_progress: Optional[ProgressCallback] = None,
        on_count: Optional[CountCallback] = None,
    ):
        """初始化采集运行器、任务配置、停止事件和进度回调。未提供停止事件时创建本地事件，并初始化结果报告与错误列表。"""
        self.cfg = cfg
        self.stop_event = stop_event or threading.Event()
        self.on_progress = on_progress
        self.on_count = on_count
        self.last_report = None
        self.errors = []

    def run(self) -> List[dict]:
        """运行阶段 01：读取历史链接作为跨分类去重基线，复用浏览器逐分类采集，并在结束、停止或异常时关闭浏览器和保存已采结果。返回本轮新增链接；任务级异常记录在错误列表中。"""
        all_results: List[dict] = []
        seen_all_links = set()
        chrome = None

        try:
            existing_urls = file_utils.load_existing_urls(self.cfg.output_dir)
            if existing_urls:
                seen_all_links.update(existing_urls)
                logger.log(f"已读取历史基线 {len(existing_urls)} 条链接，跨分类去重将从这些链接开始")
        except Exception as e:
            logger.log(f"读取历史基线失败（不影响采集）: {e}")

        try:
            logger.log(self.cfg.summary())
            logger.log("")

            chrome = browser_utils.create_browser(
                proxy=self.cfg.proxy,
                port_range=self.cfg.port_range,
                disable_images=self.cfg.disable_images,
                browser_path=self.cfg.browser_path,
            )
            tab = chrome.latest_tab

            categories = self.cfg.categories
            for i, category in enumerate(categories, 1):
                if self.stop_event.is_set():
                    break
                self._collect_category(
                    index=i,
                    total=len(categories),
                    category=category,
                    tab=tab,
                    all_results=all_results,
                    seen_all_links=seen_all_links,
                )

        except Exception as e:
            self.errors.append(str(e))
            logger.log(f"发生异常: {e}")
            logger.log_exc()

        finally:
            if chrome is not None:
                try:
                    chrome.quit()
                except Exception as e:
                    logger.log(f"关闭浏览器时出现异常（不影响保存）: {e}")

            self.last_report = file_utils.save_results(
                all_results, self.cfg.output_dir, self.cfg.categories
            )

        return all_results

    def _collect_category(
        self,
        index: int,
        total: int,
        category: config.CategoryItem,
        tab,
        all_results: List[dict],
        seen_all_links: set,
    ) -> None:
        """逐页采集单个分类，只将历史记录和本轮其他分类中未出现的链接追加到结果列表。

        首页没有链接时按配置重试。后续页若没有本分类首次出现的链接，则结束翻页。
        """
        title = category.title
        base_url = category.url

        category_total = 0
        category_new_for_all = 0
        category_skipped = 0

        try:
            logger.log(f"[{index}/{total}] {title}")
            if self.on_progress is not None:
                self.on_progress(index, total, title)

            seen_in_category = set()
            page_num = 1

            while not self.stop_event.is_set():
                if self.cfg.max_pages and page_num > self.cfg.max_pages:
                    logger.log(f"  已达到最大页数 {self.cfg.max_pages}")
                    break

                url = build_page_url(base_url, page_num)
                logger.log(f"  第 {page_num} 页: {url}")

                links = self._fetch_page_with_recovery(tab, url)
                if links is None:
                    if not self.stop_event.is_set():
                        self.errors.append(f"分类页面加载失败：{url}")
                    break

                if self.stop_event.is_set():
                    logger.log("  当前页已放弃")
                    break

                new_links = [
                    link for link in links if link not in seen_in_category
                ]

                if not new_links:
                    if page_num == 1:
                        new_links = self._retry_first_page(
                            tab, url, seen_in_category
                        )
                        if self.stop_event.is_set():
                            logger.log("  当前页已放弃")
                            break
                        if not new_links:
                            self.errors.append(f"分类首页没有采集到商品：{url}")
                            logger.log("  跳过该分类")
                            break
                    else:
                        logger.log("  无新链接，该分类采集完毕")
                        break

                page_new_for_all = 0
                page_skipped = 0
                for link in new_links:
                    seen_in_category.add(link)
                    category_total += 1

                    if link in seen_all_links:
                        category_skipped += 1
                        page_skipped += 1
                        continue
                    seen_all_links.add(link)
                    all_results.append({"title": title, "link": link})
                    category_new_for_all += 1
                    page_new_for_all += 1

                logger.log(
                    f"  新增 {len(new_links)} 条（分类累计 {category_total} 条，"
                    f"全局新增 {page_new_for_all} 条，跨分类跳过 {page_skipped} 条）"
                )
                if self.on_count is not None:
                    try:
                        self.on_count(len(all_results))
                    except Exception as e:
                        logger.log(f"  链接计数回调异常（不影响采集）: {e}")
                page_num += 1

            logger.log(
                f"  共采集 {category_total} 条（新增 {category_new_for_all} 条，"
                f"跨分类去重跳过 {category_skipped} 条）"
            )
            logger.log("")

        except Exception as e:
            self.errors.append(f"{title}: {e}")
            logger.log(f"  分类 [{title}] 出错: {e}")
            logger.log_exc()
            if category_total:
                logger.log(
                    f"  已保留该分类此前完成分页的 {category_total} 条链接"
                )
            logger.log("")

    def _fetch_page_with_recovery(self, tab, url: str) -> Optional[List[str]]:
        """打开指定列表页并提取链接；浏览器上下文丢失时等待后重试一次。停止时返回空列表，重试仍丢失时返回 None 表示页面不可恢复。"""
        try:
            tab.get(url)
            if self.stop_event.is_set():
                logger.log("  当前页已放弃")
                return []
            return collect_page_links(
                tab, stop_event=self.stop_event, xpath=self.cfg.xpath
            )
        except ContextLostError:
            if self.stop_event.is_set():
                logger.log("  当前页已放弃")
                return []
            logger.log("  页面上下文丢失，快速重试一次...")
            if self.stop_event.wait(config.CONTEXT_LOST_RETRY_DELAY):
                return []
            try:
                tab.get(url)
                if self.stop_event.is_set():
                    logger.log("  当前页已放弃")
                    return []
                return collect_page_links(
                    tab, stop_event=self.stop_event, xpath=self.cfg.xpath
                )
            except ContextLostError:
                logger.log("  页面未恢复，结束该分类")
                return None

    def _retry_first_page(self, tab, url: str, seen_in_category: set) -> List[str]:
        """在首页无新链接时按配置次数和间隔重试。取得分类内新链接即返回；停止、页面失败或重试耗尽时返回空列表。"""
        for retry in range(1, config.MAX_RETRIES + 1):
            if self.stop_event.is_set():
                break
            logger.log(f"  首页无链接，第 {retry}/{config.MAX_RETRIES} 次重试...")
            if self.stop_event.wait(config.RETRY_DELAY):
                break

            links = self._fetch_page_with_recovery(tab, url)
            if links is None:
                break
            if self.stop_event.is_set():
                break

            new_links = [link for link in links if link not in seen_in_category]
            if new_links:
                logger.log(f"  重试成功: {len(new_links)} 条")
                return new_links

        return []
