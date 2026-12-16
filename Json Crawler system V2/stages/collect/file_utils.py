"""合并域名商品链接，维护分类索引并处理文件恢复。"""
import csv
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence
from urllib.parse import urlparse

from . import config, logger
from app.url_utils import normalize_request_url
from common.atomic_io import replace_file


_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_domain_filename(domain: str) -> str:
    """替换域名中的文件名禁用字符并去除末尾句点和空格，空名称回退到 unknown_domain。"""
    safe = _INVALID_FILENAME_CHARS.sub("_", str(domain or ""))
    safe = safe.rstrip(". ")
    return safe or "unknown_domain"


DOMAIN_HEADER = ("title", "url", "md5")
INDEX_HEADER = ("title", "url")


def _load_domain_csv(file_path: str) -> Dict[str, List[str]]:
    """按分类读取并保序去重商品链接，遇到缺列或空链接的数据行时抛出带行号的 ValueError。"""
    grouped: Dict[str, List[str]] = {}
    first_row = True
    with open(file_path, "r", encoding=config.CSV_ENCODING, newline="") as f:
        for line_no, row in enumerate(csv.reader(f), 1):
            if not row or not any(str(cell).strip() for cell in row):
                continue
            if first_row:
                first_row = False
                if len(row) >= 2 and row[0].strip().lower() == DOMAIN_HEADER[0] \
                        and row[1].strip().lower() == DOMAIN_HEADER[1]:
                    continue
            if len(row) < 2:
                raise ValueError(f"第 {line_no} 行少于两列")
            title = str(row[0]).strip() or "未分类"
            link = normalize_request_url(row[1])
            if not link:
                raise ValueError(f"第 {line_no} 行缺少有效链接")
            links = grouped.setdefault(title, [])
            if link not in links:
                links.append(link)
    return grouped


def _load_legacy_domain_json(file_path: str) -> Dict[str, List[str]]:
    """读取旧版域名 JSON，跳过元数据和非列表项，按分类返回规范化并去重的链接。"""
    grouped: Dict[str, List[str]] = {}
    with open(file_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    for key, value in raw.items():
        if key in ("domain", "generated_at", "link_count"):
            continue
        if not isinstance(value, list):
            continue
        links: List[str] = []
        for raw_link in value:
            link = normalize_request_url(raw_link)
            if link and link not in links:
                links.append(link)
        if links:
            grouped[str(key)] = links
    return grouped


def load_existing_domain_data(file_path: str) -> Optional[Dict[str, List[str]]]:
    """优先读取域名 CSV，仅在文件不存在时尝试同名旧版 JSON。

    没有历史文件时返回空字典，读取失败时返回 None，供调用方区分首次采集与需要保护的旧文件。
    """
    if os.path.exists(file_path):
        try:
            return _load_domain_csv(file_path)
        except Exception as e:
            logger.log(f"读取已有文件失败，已保护原文件不覆盖: {e}")
            return None
    legacy_path = os.path.splitext(file_path)[0] + config.LEGACY_DOMAIN_FILE_EXT
    if os.path.exists(legacy_path):
        try:
            logger.log(f"已读取旧版 {os.path.basename(legacy_path)} 的历史链接，本次起写入 CSV")
            return _load_legacy_domain_json(legacy_path)
        except Exception as e:
            logger.log(f"读取旧版链接文件失败，已保护原文件不覆盖: {e}")
            return None
    return {}


def load_existing_urls(output_path: str) -> set:
    """汇总输出目录首层所有可读 CSV 中的链接，作为采集前的全局去重集合。"""
    existing_urls = set()
    if not output_path or not os.path.isdir(output_path):
        return existing_urls
    try:
        entries = os.listdir(output_path)
    except OSError as e:
        logger.log(f"扫描输出目录失败（跳过历史基线）: {e}")
        return existing_urls

    for name in entries:
        if not name.lower().endswith(config.DOMAIN_FILE_EXT):
            continue
        file_path = os.path.join(output_path, name)
        try:
            grouped = load_existing_domain_data(file_path)
        except Exception as e:
            logger.log(f"读取历史域名文件失败（跳过）: {file_path}（{e}）")
            continue
        if not grouped:
            continue
        for links in grouped.values():
            for link in links:
                existing_urls.add(link)
    return existing_urls


def build_recovery_file_path(file_path: str) -> str:
    """生成带时间戳的恢复文件路径，同名文件已存在时递增序号。"""
    base, ext = os.path.splitext(file_path)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    mark = config.RECOVERY_MARK
    candidate = f"{base}.{mark}-{stamp}{ext or config.DOMAIN_FILE_EXT}"
    counter = 2
    while os.path.exists(candidate):
        candidate = f"{base}.{mark}-{stamp}-{counter}{ext or config.DOMAIN_FILE_EXT}"
        counter += 1
    return candidate


def _index_rows(index: Dict[str, Dict[str, List[str]]]):
    """按域名和分类遍历索引，逐条产出分类标题和列表页网址。"""
    for cats in index.values():
        for title, urls in cats.items():
            for url in urls:
                yield str(title), url


def _atomic_write_index(csv_path: str, index: Dict) -> None:
    """将完整分类索引写入临时 CSV，成功后替换目标文件。"""
    def _write(tmp_path):
        """写入分类索引表头及每个分类对应的列表页网址。"""
        with open(tmp_path, "w", encoding=config.CSV_ENCODING, newline="") as f:
            writer = csv.writer(f)
            writer.writerow(INDEX_HEADER)
            writer.writerows(_index_rows(index))

    replace_file(csv_path, _write, ".csv")


def _load_index_csv(csv_path: str) -> Dict[str, Dict[str, List[str]]]:
    """按域名和分类重建网址索引，跳过空行及重复网址，缺列或网址为空时抛出 ValueError。"""
    index: Dict[str, Dict[str, List[str]]] = {}
    first_row = True
    with open(csv_path, "r", encoding=config.CSV_ENCODING, newline="") as f:
        for line_no, row in enumerate(csv.reader(f), 1):
            if not row or not any(str(cell).strip() for cell in row):
                continue
            if first_row:
                first_row = False
                if len(row) >= 2 and row[0].strip().lower() == INDEX_HEADER[0] \
                        and row[1].strip().lower() == INDEX_HEADER[1]:
                    continue
            if len(row) < 2:
                raise ValueError(f"第 {line_no} 行少于两列")
            title = str(row[0]).strip()
            url = normalize_request_url(row[1])
            if not url:
                raise ValueError(f"第 {line_no} 行缺少有效 URL")
            urls = index.setdefault(urlparse(url).netloc, {}).setdefault(title, [])
            if url not in urls:
                urls.append(url)
    return index


def _backup_broken_index(path: str, recovery_out: Optional[List[str]], error) -> None:
    """尝试将损坏的索引移至恢复路径并登记备份，移动失败时记录原因。"""
    backup_path = build_recovery_file_path(path)
    try:
        os.replace(path, backup_path)
        if recovery_out is not None:
            recovery_out.append(backup_path)
        logger.log(f"读取已有链接记录失败，原文件已备份为: {backup_path}（{error}）")
    except OSError as move_err:
        logger.log(f"读取已有链接记录失败且备份失败: {error}；备份错误: {move_err}")


def _read_index_for_append(
    csv_path: str,
    legacy_path: str,
    recovery_out: Optional[List[str]],
) -> Dict[str, Dict[str, List[str]]]:
    """依次尝试读取 CSV 和旧版 JSON 索引，遇到损坏文件时尝试备份，无可用索引时返回空字典。"""
    if os.path.exists(csv_path):
        try:
            return _load_index_csv(csv_path)
        except (OSError, ValueError, TypeError, csv.Error) as e:
            _backup_broken_index(csv_path, recovery_out, e)
    if os.path.exists(legacy_path):
        try:
            with open(legacy_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            logger.log("已读取旧版 links_index.json 的历史分类，本次起改写入 links_index.csv")
            return _normalize_index(loaded)
        except (OSError, ValueError, TypeError) as e:
            _backup_broken_index(legacy_path, recovery_out, e)
    return {}


def update_link_index(
    output_path: str,
    categories: Sequence,
    recovery_out: Optional[List[str]] = None,
) -> str:
    """将分类网址合并到历史索引并返回写入路径，保留同一域名下同名分类的不同网址。"""
    csv_path = os.path.join(output_path, config.LINK_INDEX_FILENAME)
    legacy_path = os.path.join(output_path, config.LEGACY_LINK_INDEX_FILENAME)
    index = _read_index_for_append(csv_path, legacy_path, recovery_out)

    added = 0
    title_counts: Dict[tuple, int] = {}
    for item in categories:
        title, url = _unpack_category(item)
        url = normalize_request_url(url)
        if not url:
            continue
        domain = urlparse(url).netloc
        title = str(title or "").strip()
        title_counts[(domain, title)] = title_counts.get((domain, title), 0) + 1

        urls = index.setdefault(domain, {}).setdefault(title, [])
        if url not in urls:
            urls.append(url)
            added += 1

    os.makedirs(output_path, exist_ok=True)
    _atomic_write_index(csv_path, index)
    logger.log(f"已更新链接记录: {csv_path}（新增 {added} 个分类）")

    repeated = [
        f"{domain} / {title} × {count}"
        for (domain, title), count in title_counts.items()
        if count > 1
    ]
    if repeated:
        logger.log(
            "提示: 以下分类标题在同一域名下重复，索引已保留全部 URL: "
            + "；".join(repeated)
        )
    return csv_path


def _normalize_index(loaded) -> Dict[str, Dict[str, List[str]]]:
    """将旧索引中的单个网址或网址列表整理为按域名和分类分组的去重列表。"""
    index: Dict[str, Dict[str, List[str]]] = {}
    if not isinstance(loaded, dict):
        return index
    for domain, titles in loaded.items():
        if not isinstance(titles, dict):
            continue
        bucket: Dict[str, List[str]] = {}
        for title, value in titles.items():
            if isinstance(value, dict) or value is None:
                continue
            urls: List[str] = []
            for raw in (value if isinstance(value, list) else [value]):
                raw = normalize_request_url(raw)
                if raw and raw not in urls:
                    urls.append(raw)
            if urls:
                bucket[str(title)] = urls
        if bucket:
            index[str(domain)] = bucket
    return index


def _unpack_category(item):
    """从分类对象或序列中提取标题和网址，单元素序列按只有网址处理。"""
    title = getattr(item, "title", None)
    url = getattr(item, "url", None)
    if title is None and url is None and isinstance(item, (tuple, list)):
        if len(item) >= 2:
            return item[0], item[1]
        return "", item[0] if item else ""
    return title or "", url or ""


def _link_md5(link: str) -> str:
    """只对链接的 UTF-8 字节计算 MD5，使同一链接在不同分类下具有相同标识。"""
    return hashlib.md5(link.encode("utf-8")).hexdigest()


def _write_domain_csv(file_path: str, grouped: Dict[str, List[str]]) -> int:
    """按分类原子写入域名商品表，返回写入的链接总数，包含已有的历史链接。"""
    total = sum(len(links) for links in grouped.values())

    def _write(tmp_path):
        """逐行写入分类标题、商品链接以及由该链接计算的 MD5。"""
        with open(tmp_path, "w", encoding=config.CSV_ENCODING, newline="") as f:
            writer = csv.writer(f)
            writer.writerow(DOMAIN_HEADER)
            for cat, links in grouped.items():
                for link in links:
                    writer.writerow([str(cat), link, _link_md5(link)])

    replace_file(file_path, _write, ".csv")
    return total


@dataclass
class SaveReport:
    total_rows: int = 0
    written_rows: int = 0
    domain_files: int = 0
    written_files: List[str] = field(default_factory=list)
    recovery_files: List[str] = field(default_factory=list)     # 因原文件读/写失败而另存的副本
    index_recovery_files: List[str] = field(default_factory=list)  # 索引损坏时的备份文件
    index_error: Optional[str] = None
    errors: List[str] = field(default_factory=list)
    error: Optional[str] = None

    def describe(self) -> str:
        """汇总文件数、写入行数、恢复副本和错误信息，返回界面显示的保存摘要。"""
        if self.error:
            return f"保存失败: {self.error}"
        if not self.total_rows:
            parts = ["本次没有新增可保存的链接"]
        else:
            parts = [
                f"共写入 {self.domain_files} 个域名文件、"
                f"{self.written_rows} 条链接"
            ]
            if self.recovery_files:
                parts.append(f"其中 {len(self.recovery_files)} 个为恢复文件")
            unwritten = self.total_rows - self.written_rows
            if unwritten > 0:
                parts.append(f"另有 {unwritten} 条未能写入")
            if self.index_recovery_files:
                parts.append(f"索引备份 {len(self.index_recovery_files)} 个")
        if self.index_error:
            parts.append(f"索引更新失败（域名文件不受影响）: {self.index_error}")
        return "；".join(parts)


def save_results(
    rows: Sequence[dict],
    output_path: str,
    categories: Sequence = (),
) -> SaveReport:
    """更新分类索引，按域名合并历史链接与本轮结果，返回写入统计和错误报告。

    索引更新失败时继续保存商品链接。旧文件无法读取时另存本轮数据，正式文件写入失败时另存合并结果。
    """
    report = SaveReport(total_rows=len(rows))

    try:
        os.makedirs(output_path, exist_ok=True)
    except OSError as e:
        report.error = f"创建输出目录失败: {e}"
        report.errors.append(report.error)
        logger.log(report.error)
        return report

    try:
        update_link_index(
            output_path, categories, recovery_out=report.index_recovery_files
        )
    except Exception as e:
        logger.log(f"更新分类索引失败（不影响域名 CSV 写出）: {e}")
        report.index_error = str(e)
        report.errors.append(f"索引更新失败：{e}")

    logger.log(f"采集结束: 共 {len(rows)} 条链接")

    if not rows:
        logger.log("本次没有新增可保存的链接")
        return report

    domain_groups: Dict[str, List[dict]] = {}
    for raw_row in rows:
        row = dict(raw_row, link=normalize_request_url(raw_row["link"]))
        domain = urlparse(row["link"]).netloc
        domain_groups.setdefault(domain, []).append(row)

    for domain, domain_rows in domain_groups.items():
        safe_domain = _safe_domain_filename(domain)
        file_name = f"{safe_domain}{config.DOMAIN_FILE_EXT}"
        file_path = os.path.join(output_path, file_name)

        existing = load_existing_domain_data(file_path)

        if existing is None:
            recovery_path = build_recovery_file_path(file_path)
            recovery_grouped: Dict[str, List[str]] = {}
            for row in domain_rows:
                cat = str(row.get("title") or "").strip() or "未分类"
                links = recovery_grouped.setdefault(cat, [])
                if row["link"] not in links:
                    links.append(row["link"])
            try:
                report.written_rows += _write_domain_csv(
                    recovery_path, recovery_grouped
                )
                report.recovery_files.append(recovery_path)
                report.written_files.append(recovery_path)
                logger.log(
                    f"原文件读取失败，已禁止覆盖: {file_path}"
                    f"；本轮结果另存为: {recovery_path}"
                )
            except Exception as e:
                logger.log(f"写入恢复文件也失败: {recovery_path}（{e}）")
                report.errors.append(f"域名文件未能写入：{file_path}")
            continue

        merged = {cat: list(links) for cat, links in existing.items()}
        added = 0
        for row in domain_rows:
            cat = str(row.get("title") or "").strip() or "未分类"
            links = merged.setdefault(cat, [])
            if row["link"] not in links:
                links.append(row["link"])
                added += 1

        try:
            report.written_rows += _write_domain_csv(file_path, merged)
        except Exception as e:
            recovery_path = build_recovery_file_path(file_path)
            try:
                report.written_rows += _write_domain_csv(recovery_path, merged)
                report.recovery_files.append(recovery_path)
                report.written_files.append(recovery_path)
                logger.log(
                    f"写入失败，原文件已保护: {file_path}；"
                    f"合并结果另存为: {recovery_path}（{e}）"
                )
            except Exception as e2:
                logger.log(f"写入恢复文件也失败: {recovery_path}（{e2}）")
                report.errors.append(f"域名文件未能写入：{file_path}")
            continue

        report.written_files.append(file_path)
        prev_total = sum(len(v) for v in existing.values())
        merged_total = sum(len(v) for v in merged.values())
        logger.log(
            f"已保存: {file_path}（已有 {prev_total} 条 + 新增 {added} 条"
            f" = 合并 {merged_total} 条）"
        )

    report.domain_files = len(report.written_files)
    logger.log(
        f"共 {report.domain_files} 个域名文件（输入分组 {len(domain_groups)} 个）"
    )
    return report
