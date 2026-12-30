"""
用法:
    python collect_links.py

运行后在控制台依次输入:
    1) 项目路径（直接回车默认脚本同目录）。
    2) 采集参数字典（可空，直接回车使用默认；可只写要改的键）:
       {
         "max_pages": 0,                      # 每个分类最大页数，0 不限制
         "xpath": "",                         # 可选的商品链接 XPath
         "proxy": "http://127.0.0.1:7897",    # 空字符串关闭代理
         "browser_path": "",                  # 默认自动查找 Chrome/Edge
         "fill_md5_only": false               # 只补齐已有 CSV 的 MD5
       }
    3) 分类链接字典（如 {"分类": "https://..."}；仅补 MD5 时跳过）。

兼容原命令行参数 --max-pages、--xpath、--proxy、--browser-path、--fill-md5-only；
命令行参数作为本次字典的默认值，字典中显式填写的值优先。

依赖: DrissionPage（使用本机 Chrome/Edge）。
"""
import argparse
import ast
import csv
import hashlib
import json
import os
import random
import re
import sys
import time
from html import unescape
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlparse, urlunparse, urlsplit, urlunsplit

MAX_RETRIES = 3            # 首页无链接时的重试次数
RETRY_DELAY = 2.0          # 首页重试间隔（秒）
PAGE_WAIT = 0.35           # 打开列表页后等待渲染（秒）
CONTEXT_LOST_DELAY = 0.8   # 页面上下文丢失后的重试间隔（秒）
PORT_RANGE = (9222, 9322)
BROWSER_START_RETRIES = 3
DEFAULT_PROXY = "http://127.0.0.1:7897"
CSV_ENCODING = "utf-8-sig"
DOMAIN_HEADER = ("title", "url", "md5")
INDEX_HEADER = ("title", "url")
DEFAULT_OPTIONS = {
    "max_pages": 0,
    "xpath": "",
    "proxy": DEFAULT_PROXY,
    "browser_path": "",
    "fill_md5_only": False,
}


def log(message=""):
    print(message, flush=True)


# ---------- URL 规范化 ----------

_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2043\u2212\u2e3a\u2e3b\ufe58\ufe63\uff0d"
_DASH_TABLE = str.maketrans({ch: "-" for ch in _DASHES})
_ENCODED_DASHES = re.compile(
    "|".join(re.escape(quote(ch, safe="")) for ch in _DASHES), re.IGNORECASE
)


def normalize_url(url):
    """统一横杠并对路径/查询/锚点做 UTF-8 百分号编码，保留已有转义，与 V2 一致。"""
    value = _ENCODED_DASHES.sub("-", str(url or "").strip().translate(_DASH_TABLE))
    if not value:
        return value
    parts = urlsplit(value)

    def encode(text, safe):
        text = re.sub(r"%(?![0-9a-fA-F]{2})", "%25", text)
        encoded = quote(text, safe=safe + "%", encoding="utf-8")
        return re.sub(r"%[0-9a-fA-F]{2}", lambda m: m.group(0).upper(), encoded)

    return urlunsplit((
        parts.scheme, parts.netloc,
        encode(parts.path, "/:@!$&'()*+,;="),
        encode(parts.query, "/?:@!$&'()*+,;="),
        encode(parts.fragment, "/?:@!$&'()*+,;="),
    ))


def link_md5(link):
    return hashlib.md5(link.encode("utf-8")).hexdigest()


# ---------- 分类解析与页面提取 ----------

def read_block(prompt):
    """打印提示后逐行读取控制台输入，遇到空行或 EOF 结束，返回合并文本。"""
    print(prompt, flush=True)
    lines = []
    while True:
        try:
            line = input()
        except EOFError:
            break
        if not line.strip():
            break
        lines.append(line)
    return "\n".join(lines)


def ask_output_dir():
    """第一次输入：项目路径（空直接回车用脚本同目录）；结果目录为 <路径>/Json，路径本身以 Json 结尾则直接用它。"""
    default = os.path.dirname(os.path.abspath(__file__))
    try:
        raw = input(f"请输入项目路径（直接回车使用 {default}）：").strip().strip('"').strip("'")
    except EOFError:
        raw = ""
    project = os.path.abspath(raw or default)
    if os.path.isfile(project):
        raise ValueError(f"路径是文件而不是目录：{project}")
    if os.path.basename(project).lower() == "json":
        return project
    return os.path.join(project, "Json")


def read_link_dict():
    """第三次输入：链接字典（Python 字面量或 JSON，值为单个 URL 或 URL 列表）。"""
    return read_block('请输入链接字典（如 {"分类": "https://..."} 或 {"分类": ["url1", "url2"]}，可多行粘贴，输入空行结束）：')


def parse_link_dict(text):
    """解析链接字典为 [(title, url)]；不是合法字典时退回按行解析「标题, URL」/纯 URL。"""
    raw = (text or "").strip()
    data = None
    for loader in (ast.literal_eval, json.loads):
        try:
            parsed = loader(raw)
        except Exception:
            continue
        if isinstance(parsed, dict):
            data = parsed
            break
    if data is None:
        return parse_categories(raw)

    categories = []
    for title, value in data.items():
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            if not isinstance(item, str):
                continue
            url = normalize_url(item)
            parsed = urlsplit(url)
            if parsed.scheme in ("http", "https") and parsed.netloc:
                categories.append((str(title or "").strip(), url))
    return categories


def parse_categories(text):
    """每行取第一个 HTTP(S) 网址并识别可选标题，返回 [(title, url)]，URL 末尾缺失标题时取路径末段。"""
    categories = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.search(r"(https?://[^\s,\"\')\]]+)", line)
        if not match:
            continue
        url = normalize_url(match.group(1))
        start = match.start(1)
        title = ""
        key = re.search(r"[\"']([^\"']+)[\"']\s*:\s*\[", line[:start])
        if key:
            title = key.group(1).strip()
        if not title:
            title = re.sub(r"[\",\)\]]+$", "", line[:start].strip(" \t,(\"'")).strip()
        if not title:
            title = urlparse(url).path.split("/")[-1]
        categories.append((title, url))
    return categories


def build_page_url(base_url, page_num):
    """第 1 页用归一化后的原网址；后续页保留原有查询参数并覆盖 page=N。"""
    base_url = normalize_url(base_url)
    if page_num <= 1:
        return base_url
    parsed = urlparse(base_url)
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
             if key != "page"]
    query.append(("page", str(page_num)))
    return urlunparse(parsed._replace(query=urlencode(query)))


HREF_PATTERN = re.compile(r'\bhref\s*=\s*["\']([^"\']+)', re.IGNORECASE)
META_PATTERN = re.compile(r"var\s+meta\s*=\s*(\{.+?\});\s*(?:\n|</script>)", re.DOTALL)
HANDLE_PATTERN = re.compile(r'"handle"\s*:\s*"([^"]+)"')


def canonical_product_link(raw, page_url):
    """只接受当前站点的商品地址，兼容语言前缀和分类内商品路径。"""
    base = urlsplit(normalize_url(page_url))
    target = urlsplit(normalize_url(urljoin(page_url, unescape(str(raw or "")))))
    if target.scheme not in ("http", "https") or target.netloc.casefold() != base.netloc.casefold():
        return ""
    match = re.search(r"(?:^|/)products/([^/]+)/?$", target.path, re.IGNORECASE)
    if not match:
        return ""
    return f"{base.scheme}://{base.netloc}/products/{match.group(1)}"


def extract_product_links(html_text, page_url):
    """从 href、var meta 的 products 与页面中的 "handle" 文本提取商品链接，按 handle 保序去重。"""
    base = urlparse(normalize_url(page_url))
    base = f"{base.scheme}://{base.netloc}"
    seen, links = set(), []

    def add(raw):
        link = canonical_product_link(raw, page_url)
        if link and link not in seen:
            seen.add(link)
            links.append(link)

    for href in HREF_PATTERN.findall(html_text):
        add(href)

    meta = META_PATTERN.search(html_text)
    if meta:
        try:
            for product in json.loads(meta.group(1)).get("products", []):
                handle = str(product.get("handle") or "").strip("/")
                if handle and not re.search(r"[/?#]", handle):
                    add(f"{base}/products/{handle}")
        except (ValueError, TypeError, AttributeError):
            pass

    for handle in HANDLE_PATTERN.findall(html_text):
        if re.search(rf"[\"']/products/{re.escape(handle)}(?=[/?#\"'<>\s]|$)", html_text, re.IGNORECASE):
            add(f"{base}/products/{handle}")

    return links


_XPATH_JS = """
return (() => {
  const results = [];
  try {
    const snap = document.evaluate(__XPATH__, document, null,
      XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
    for (let i = 0; i < snap.snapshotLength; i++) {
      const node = snap.snapshotItem(i);
      const val = node.nodeType === 2 ? node.value : (node.href || node.textContent || '');
      if (val) results.push(val.trim());
    }
  } catch (e) { return {__xpath_error__: String(e)}; }
  return results;
})();
"""


def extract_links_by_xpath(tab, xpath):
    """执行 XPath 并只保留 /products/<handle> 的绝对链接；语法错误抛 ValueError。"""
    result = tab.run_js(_XPATH_JS.replace("__XPATH__", json.dumps(xpath)))
    if isinstance(result, dict) and result.get("__xpath_error__"):
        raise ValueError(f"XPath 无效: {result['__xpath_error__']}")

    seen, links = set(), []
    for raw in result or []:
        link = canonical_product_link(raw, tab.url)
        if link and link not in seen:
            seen.add(link)
            links.append(link)
    return links


def read_page_links(tab, xpath):
    if xpath:
        return extract_links_by_xpath(tab, xpath)
    html_text = tab.run_js("return document.documentElement.outerHTML;")
    return extract_product_links(str(html_text or ""), tab.url)


def fetch_links(tab, url, xpath):
    """打开列表页并提取链接；上下文丢失等待后重试一次，仍失败返回 None。"""
    from DrissionPage.errors import ContextLostError

    try:
        tab.get(url)
        time.sleep(PAGE_WAIT)
        return read_page_links(tab, xpath)
    except ContextLostError:
        log("  页面上下文丢失，快速重试一次...")
        time.sleep(CONTEXT_LOST_DELAY)
        try:
            tab.get(url)
            time.sleep(PAGE_WAIT)
            return read_page_links(tab, xpath)
        except ContextLostError:
            return None


# ---------- 采集流程 ----------

def retry_first_page(tab, url, xpath):
    for attempt in range(1, MAX_RETRIES + 1):
        log(f"  首页无链接，第 {attempt}/{MAX_RETRIES} 次重试...")
        time.sleep(RETRY_DELAY)
        links = fetch_links(tab, url, xpath)
        if links is None:
            break
        if links:
            log(f"  重试成功: {len(links)} 条")
            return links
    return []


def collect_category(tab, title, base_url, xpath, max_pages, seen_all, rows, errors):
    """逐页采集单个分类：只把未在 seen_all（历史+其他分类）出现的链接追加到 rows。"""
    seen_in_category = set()
    total = skipped = added = 0
    page_num = 1
    while True:
        if max_pages and page_num > max_pages:
            log(f"  已达到最大页数 {max_pages}")
            break
        url = build_page_url(base_url, page_num)
        log(f"  第 {page_num} 页: {url}")
        links = fetch_links(tab, url, xpath)
        if links is None:
            errors.append(f"分类页面加载失败：{url}")
            break

        new_links = [link for link in links if link not in seen_in_category]
        if not new_links:
            if page_num == 1:
                new_links = retry_first_page(tab, url, xpath)
                if not new_links:
                    errors.append(f"分类首页没有采集到商品：{url}")
                    log("  跳过该分类")
                    break
            else:
                log("  无新链接，该分类采集完毕")
                break

        page_new = page_skipped = 0
        for link in new_links:
            seen_in_category.add(link)
            total += 1
            if link in seen_all:
                skipped += 1
                page_skipped += 1
                continue
            seen_all.add(link)
            rows.append({"title": title, "link": link})
            added += 1
            page_new += 1
        log(f"  新增 {len(new_links)} 条（分类累计 {total} 条，全局新增 {page_new} 条，跨分类跳过 {page_skipped} 条）")
        page_num += 1
    log(f"  共采集 {total} 条（新增 {added} 条，跨分类去重跳过 {skipped} 条）")
    log("")


# ---------- 文件读写 ----------

def _safe_domain(domain):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(domain or "")).rstrip(". ")
    return name or "unknown_domain"


def recovery_path(path):
    stem, ext = os.path.splitext(path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    candidate = f"{stem}.recovery-{stamp}{ext or '.csv'}"
    counter = 2
    while os.path.exists(candidate):
        candidate = f"{stem}.recovery-{stamp}-{counter}{ext or '.csv'}"
        counter += 1
    return candidate


def atomic_write(path, write_fn):
    """写同目录临时文件后 os.replace，Windows 占用时短暂重试。"""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        write_fn(tmp)
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.2)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def iter_link_rows(path, *, include_md5=False):
    """共享 CSV 校验；分类归并和索引去重由各自调用方负责。"""
    if not os.path.exists(path):
        return
    first_row = True
    md5_index = 2
    with open(path, "r", encoding=CSV_ENCODING, newline="") as f:
        for line_no, row in enumerate(csv.reader(f), 1):
            if not row or not any(str(cell).strip() for cell in row):
                continue
            if first_row:
                first_row = False
                if len(row) >= 2 and row[0].strip().lower() == "title" and row[1].strip().lower() == "url":
                    headers = [cell.strip().lower() for cell in row]
                    md5_index = headers.index("md5") if "md5" in headers else None
                    continue
            if len(row) < 2:
                raise ValueError(f"第 {line_no} 行少于两列")
            link = normalize_url(row[1])
            parsed = urlsplit(link)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"第 {line_no} 行缺少有效链接")
            item = (str(row[0]).strip(), link)
            if include_md5:
                md5 = row[md5_index] if md5_index is not None and len(row) > md5_index else ""
                yield (*item, md5)
            else:
                yield item


def read_domain_csv(path, *, md5_by_url=None):
    """返回 {分类: [链接]}；损坏文件抛异常，禁止静默覆盖。"""
    grouped, seen = {}, {}
    for title, link, md5 in iter_link_rows(path, include_md5=True):
        if md5_by_url is not None and md5.strip():
            previous = md5_by_url.get(link)
            if previous is not None and previous.strip() != md5.strip():
                raise ValueError(f"同一链接存在冲突的 MD5，禁止覆盖：{link}")
            md5_by_url[link] = md5
        title = title or "未分类"
        links = grouped.setdefault(title, [])
        known = seen.setdefault(title, set())
        if link not in known:
            links.append(link)
            known.add(link)
    return grouped


def write_domain_csv(path, grouped, *, md5_by_url=None):
    def write(tmp):
        with open(tmp, "w", encoding=CSV_ENCODING, newline="") as f:
            writer = csv.writer(f)
            writer.writerow(DOMAIN_HEADER)
            for title, links in grouped.items():
                for link in links:
                    existing_md5 = (md5_by_url or {}).get(link, "")
                    writer.writerow([title, link, existing_md5 if existing_md5.strip() else link_md5(link)])
    atomic_write(path, write)


def domain_csv_files(output_dir):
    """只枚举域名链接表，不操作分类索引、恢复副本、隐藏文件和锁文件。"""
    if not os.path.isdir(output_dir):
        return []
    files = []
    for name in sorted(os.listdir(output_dir)):
        lowered = name.lower()
        if (not lowered.endswith(".csv") or lowered == "links_index.csv"
                or ".recovery-" in lowered or name.startswith((".", "~$"))
                or not os.path.isfile(os.path.join(output_dir, name))):
            continue
        files.append(os.path.join(output_dir, name))
    return files


def fill_missing_md5_in_csv(path):
    """仅补空值，返回 (补齐行数, 是否改写)；整表校验成功后才原子写入。"""
    with open(path, "r", encoding=CSV_ENCODING, newline="") as fh:
        rows = list(csv.reader(fh, strict=True))
    first = next((index for index, row in enumerate(rows) if row and any(cell.strip() for cell in row)), None)
    if first is None:
        return 0, False
    header = rows[first]
    has_header = len(header) >= 2 and [cell.strip().lower() for cell in header[:2]] == ["title", "url"]
    changed = False
    md5_index = 2
    if has_header:
        headers = [cell.strip().lower() for cell in header]
        if headers.count("md5") > 1:
            raise ValueError("CSV 中存在多个 md5 列，禁止自动改写")
        if "md5" in headers:
            md5_index = headers.index("md5")
            if md5_index != 2:
                # 标准输出将 MD5 放在第三列，同时保留其余列及数据。
                for row in rows[first:]:
                    if row and any(cell.strip() for cell in row):
                        row.extend([""] * max(0, md5_index + 1 - len(row)))
                        row.insert(2, row.pop(md5_index))
                changed = True
        else:
            for index in range(first, len(rows)):
                row = rows[index]
                if row and any(cell.strip() for cell in row):
                    row.insert(2, "md5" if index == first else "")
            changed = True
    filled = 0
    for index in range(first + int(has_header), len(rows)):
        row = rows[index]
        if not row or not any(cell.strip() for cell in row):
            continue
        if len(row) < 2:
            raise ValueError(f"第 {index + 1} 行少于两列，禁止自动改写")
        link = normalize_url(row[1])
        parsed = urlsplit(link)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError(f"第 {index + 1} 行缺少有效链接，禁止自动改写")
        if len(row) < 3:
            row.extend([""] * (3 - len(row)))
        if not row[2].strip():
            row[2] = link_md5(link)
            filled += 1
            changed = True
    if changed:
        def write(tmp):
            with open(tmp, "w", encoding=CSV_ENCODING, newline="") as fh:
                csv.writer(fh).writerows(rows)
        atomic_write(str(path), write)
    return filled, changed


def fill_missing_md5(output_dir):
    total, errors = 0, []
    for path in domain_csv_files(output_dir):
        try:
            filled, changed = fill_missing_md5_in_csv(path)
        except (OSError, ValueError, csv.Error) as exc:
            message = f"MD5 补齐失败，原文件未覆盖：{path}（{exc}）"
            errors.append(message)
            log(f"警告：{message}")
        else:
            total += filled
            if changed:
                log(f"已检查并补齐 MD5：{path}（新增 {filled} 个值，已有非空值保持不变）")
    return total, errors


def load_baseline(output_dir):
    """读取有效域名 CSV 的链接作为去重基线，读不了的文件跳过并提示。"""
    urls = set()
    for path in domain_csv_files(output_dir):
        try:
            grouped = read_domain_csv(path)
        except Exception as e:
            log(f"读取历史文件失败（跳过）: {os.path.basename(path)}（{e}）")
            continue
        for links in grouped.values():
            urls.update(links)
    return urls


def read_index_csv(path):
    return list(dict.fromkeys(iter_link_rows(path)))


def update_index(output_dir, categories):
    """把本次分类追加到 links_index.csv（按 (title, url) 去重）；旧索引损坏时先备份再重建。"""
    path = os.path.join(output_dir, "links_index.csv")
    try:
        pairs = read_index_csv(path)
    except Exception as e:
        backup = recovery_path(path)
        try:
            os.replace(path, backup)
            log(f"索引读取失败，原文件已备份为: {backup}（{e}）")
        except OSError as move_err:
            raise OSError(f"索引读取失败且备份失败，禁止覆盖原文件：{e}；{move_err}") from move_err
        pairs = []
    known = set(pairs)
    added = 0
    for title, url in categories:
        item = (str(title or "").strip(), normalize_url(url))
        if item[1] and item not in known:
            known.add(item)
            pairs.append(item)
            added += 1

    def write(tmp):
        with open(tmp, "w", encoding=CSV_ENCODING, newline="") as f:
            writer = csv.writer(f)
            writer.writerow(INDEX_HEADER)
            writer.writerows(pairs)

    atomic_write(path, write)
    log(f"已更新链接记录: {path}（新增 {added} 个分类）")


def save_results(rows, output_dir, categories):
    """更新索引并按域名合并历史与新链接，返回 (写入总行数, 错误列表)。"""
    errors = []
    written = 0
    os.makedirs(output_dir, exist_ok=True)

    try:
        update_index(output_dir, categories)
    except Exception as e:
        log(f"更新分类索引失败（不影响域名 CSV）: {e}")
        errors.append(f"索引更新失败：{e}")

    groups = {}
    for row in rows:
        domain = urlparse(row["link"]).netloc
        groups.setdefault(domain, []).append(row)

    for domain, domain_rows in groups.items():
        path = os.path.join(output_dir, f"{_safe_domain(domain)}.csv")
        incoming = {}
        for row in domain_rows:
            title = str(row.get("title") or "").strip() or "未分类"
            links = incoming.setdefault(title, [])
            if row["link"] not in links:
                links.append(row["link"])
        incoming_total = sum(len(v) for v in incoming.values())

        md5_by_url = {}
        try:
            existing = read_domain_csv(path, md5_by_url=md5_by_url)
        except Exception as e:
            recovery = recovery_path(path)
            try:
                write_domain_csv(recovery, incoming)
                written += incoming_total
                log(f"原文件读取失败，已禁止覆盖: {path}；本轮结果另存为: {recovery}（{e}）")
                errors.append(f"域名文件读取失败，本轮结果另存为：{recovery}")
            except Exception as write_err:
                log(f"写入恢复文件也失败: {recovery}（{write_err}）")
                errors.append(f"域名文件未能写入：{path}")
            continue

        merged = {title: list(links) for title, links in existing.items()}
        added = 0
        for title, links in incoming.items():
            target = merged.setdefault(title, [])
            for link in links:
                if link not in target:
                    target.append(link)
                    added += 1
        total = sum(len(v) for v in merged.values())
        prev_total = sum(len(v) for v in existing.values())

        try:
            write_domain_csv(path, merged, md5_by_url=md5_by_url)
        except Exception as e:
            recovery = recovery_path(path)
            try:
                write_domain_csv(recovery, merged, md5_by_url=md5_by_url)
                written += total
                log(f"写入失败，原文件已保护: {path}；合并结果另存为: {recovery}（{e}）")
                errors.append(f"域名文件写入失败，合并结果另存为：{recovery}")
            except Exception as write_err:
                log(f"写入恢复文件也失败: {recovery}（{write_err}）")
                errors.append(f"域名文件未能写入：{path}")
            continue

        written += total
        log(f"已保存: {path}（已有 {prev_total} 条 + 新增 {added} 条 = 合并 {total} 条）")

    return written, errors


# ---------- 浏览器 ----------

def find_browser_path(explicit=""):
    candidates = [
        explicit, os.environ.get("CHROME_PATH"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return ""


def create_browser(proxy, browser_path=""):
    """启动无痕、禁图、可带代理的 Chromium，随机端口失败时重试。"""
    try:
        from DrissionPage import Chromium, ChromiumOptions
    except ImportError as e:
        raise RuntimeError("缺少 DrissionPage，请先执行: pip install DrissionPage") from e

    path = find_browser_path(browser_path)
    if not path:
        raise RuntimeError("找不到 Chrome/Edge，可用 --browser-path 指定，或设置环境变量 CHROME_PATH")

    options = ChromiumOptions()
    options.set_browser_path(path)
    options.incognito(on_off=True)
    options.set_argument("--blink-settings=imagesEnabled=false")
    if proxy:
        options.set_argument(f"--proxy-server={proxy}")

    last_error = None
    for attempt in range(BROWSER_START_RETRIES):
        port = random.randint(*PORT_RANGE)
        options.set_local_port(port)
        try:
            chrome = Chromium(options)
            log(f"浏览器启动成功，端口: {port}")
            return chrome
        except Exception as e:
            last_error = e
            log(f"端口 {port} 启动失败 ({attempt + 1}/{BROWSER_START_RETRIES}): {e}")
    raise RuntimeError(f"无法启动浏览器: {last_error}")


# ---------- 入口 ----------

def parse_options(text, defaults=None):
    """读取 JSON/Python 参数字典；空输入保留本次默认值。"""
    options = dict(DEFAULT_OPTIONS)
    if defaults is not None:
        options.update(defaults)
    raw = (text or "").strip()
    if not raw:
        return options
    for loader in (ast.literal_eval, json.loads):
        try:
            parsed = loader(raw)
        except (ValueError, SyntaxError, TypeError, RecursionError):
            continue
        if isinstance(parsed, dict):
            options.update(parsed)
            return options
    raise ValueError("采集参数不是合法的字典格式")


def normalize_options(options):
    if not isinstance(options, dict) or not all(isinstance(key, str) for key in options):
        raise ValueError("采集参数必须是以字符串为键的字典")
    unknown = set(options) - set(DEFAULT_OPTIONS)
    if unknown:
        raise ValueError(f"未知采集参数：{', '.join(sorted(unknown))}")
    result = dict(DEFAULT_OPTIONS)
    result.update(options)
    pages = result["max_pages"]
    if not isinstance(pages, int) or isinstance(pages, bool) or pages < 0:
        raise ValueError("max_pages 必须为 0 或正整数")
    if not isinstance(result["fill_md5_only"], bool):
        raise ValueError("fill_md5_only 必须是 true/false，而不是字符串或数字")
    for key in ("xpath", "proxy", "browser_path"):
        if result[key] is None:
            result[key] = ""
        elif not isinstance(result[key], str):
            raise ValueError(f"{key} 必须是字符串，留空使用空字符串")
        result[key] = result[key].strip()
    return result


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="采集 Shopify 分类页商品链接（控制台依次输入项目路径、采集参数字典和分类链接字典）")
    parser.set_defaults(**DEFAULT_OPTIONS)
    parser.add_argument("--max-pages", type=int, help="兼容参数：每个分类最多采集页数，0 不限制")
    parser.add_argument("--xpath", help="兼容参数：用 XPath 提取商品链接")
    parser.add_argument("--proxy", help='兼容参数：浏览器代理，传 "" 关闭（默认 %(default)s）')
    parser.add_argument("--browser-path", help="兼容参数：浏览器可执行文件路径")
    parser.add_argument("--fill-md5-only", action="store_true", help="兼容参数：只补齐已有域名 CSV 的空 MD5，不输入分类、不启动浏览器")
    args = parser.parse_args(argv)
    if args.max_pages < 0:
        parser.error("--max-pages 必须为 0 或正整数")
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        output_dir = ask_output_dir()
    except (ValueError, OSError) as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    try:
        raw_text = read_block('请输入采集参数字典（可空，直接回车使用默认；如 {"max_pages": 5, "fill_md5_only": false}）：')
        options = normalize_options(parse_options(raw_text, vars(args)))
    except ValueError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 2
    categories = [] if options["fill_md5_only"] else parse_link_dict(read_link_dict())
    if not categories and not options["fill_md5_only"]:
        print("错误：没有解析到有效的分类 URL", file=sys.stderr)
        return 2

    os.makedirs(output_dir, exist_ok=True)
    filled_md5, errors = fill_missing_md5(output_dir)
    if options["fill_md5_only"]:
        log(f"MD5 检查结束：补齐 {filled_md5} 个值，失败 {len(errors)} 个文件")
        return (3 if filled_md5 else 1) if errors else 0
    log(f"解析到 {len(categories)} 个分类")
    log(f"最大页数: {options['max_pages'] or '不限制'}；保存目录: {output_dir}")
    baseline = load_baseline(output_dir)
    if baseline:
        log(f"已读取历史链接 {len(baseline)} 条，本次跨分类去重从此基线开始")

    rows = []
    chrome = None
    written = 0
    try:
        log("")
        chrome = create_browser(options["proxy"], options["browser_path"])
        tab = chrome.latest_tab
        for index, (title, url) in enumerate(categories, 1):
            log(f"[{index}/{len(categories)}] {title}")
            try:
                collect_category(tab, title, url, options["xpath"], options["max_pages"], baseline, rows, errors)
            except Exception as e:
                errors.append(f"{title}: {e}")
                log(f"  分类 [{title}] 出错: {e}")
    except KeyboardInterrupt:
        errors.append("采集被用户中断")
        log("收到中断，保存已采集结果...")
    except Exception as e:
        errors.append(str(e))
        log(f"发生异常: {e}")
    finally:
        if chrome is not None:
            try:
                chrome.quit()
            except Exception:
                pass
        try:
            written, save_errors = save_results(rows, output_dir, categories)
            errors.extend(save_errors)
        except Exception as e:
            errors.append(f"保存失败：{e}")
            log(f"保存失败: {e}")

    log(f"采集结束: 本轮新增 {len(rows)} 条链接")
    fail_path = os.path.join(output_dir, "_stage01_failures.txt")
    if errors:
        with open(fail_path, "w", encoding="utf-8") as f:
            f.write("\n".join(errors))
        for item in errors:
            log(f"警告: {item}")
        log(f"失败清单: {fail_path}")
        return 3 if written or filled_md5 else 1
    if os.path.exists(fail_path):
        os.remove(fail_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
