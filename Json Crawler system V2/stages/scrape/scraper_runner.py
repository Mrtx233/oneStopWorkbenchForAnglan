"""按域名续采商品并分批保存汇总记录。"""
import json
import os
import re
import time
from typing import Callable, List, Optional

from . import browser as browser_utils
from . import config, file_utils, logger
from . import network as network_utils
from .product_analysis import (
    needs_description_refresh, needs_option_refresh,
    parse_product_object, standardize_size_values,
)
from common.product_model import Product, ProductDataError, is_size_name

DELAY = config.DELAY
TRANSIENT_RETRY_DELAY = config.TRANSIENT_RETRY_DELAY
FLUSH_EVERY = 10
FLUSH_INTERVAL = 15.0
create_browser = browser_utils.create_browser
fetch_json = network_utils.fetch_json
group_targets_by_json_url = network_utils.group_targets_by_json_url
read_targets = file_utils.read_targets
save_json = file_utils.save_json
FileStatusCallback = Callable[[int, str, str], None]   # 回调：文件序号、文案、状态
ProgressCallback = Callable[[float, float, str], None]  # 回调：当前数、总数、文案


class ScraperRunner:
    def __init__(self, task_files, task_folder, stop_event,
                 on_file_status: Optional[FileStatusCallback] = None,
                 on_progress: Optional[ProgressCallback] = None,
                 skip_positions=None, use_standard_sizes=True, keep_description_images=False,
                 keep_description_tables=False, browser_path=None, description_to_ul=False):
        """记录输入文件、项目目录、停止信号和进度回调，设置浏览器路径和商品清洗选项。"""
        self.task_files = task_files
        self.task_folder = task_folder
        self.stop_event = stop_event
        self.on_file_status = on_file_status
        self.on_progress = on_progress
        self.skip_positions = list(skip_positions or [])
        self.use_standard_sizes = bool(use_standard_sizes)
        self.keep_description_images = bool(keep_description_images)
        self.keep_description_tables = bool(keep_description_tables)
        self.description_to_ul = bool(description_to_ul)
        self.browser_path = browser_path or None

    def _emit_file_status(self, index, text, state):
        """向回调传递文件序号、提示和状态，忽略回调异常以便继续采集。"""
        if self.on_file_status is None:
            return
        try:
            self.on_file_status(index, text, state)
        except Exception:
            pass

    def _emit_progress(self, current, total, text=""):
        """向回调传递当前进度、总量和说明，忽略回调异常以便继续采集。"""
        if self.on_progress is None:
            return
        try:
            self.on_progress(current, total, text)
        except Exception:
            pass

    @staticmethod
    def _handle_of_json_url(json_url):
        """提取商品 JSON 文件名主干作为日志标识，替换非法字符，空名称回退为 product。"""
        base = os.path.splitext(os.path.basename(json_url))[0]
        base = base.strip() or "product"
        base = re.sub(r'[\\/:*?"<>|]', "_", base)
        return base

    def run(self) -> List[dict]:
        """按域名续采并分批保存商品，返回本轮输入中已写入汇总文件的商品字典列表。

        校验历史记录后按 JSON 地址去重，内容冲突时拒绝覆盖。只请求新增或需要补采的商品。
        状态码非 200 或数据为空时延迟重试一次。单件商品解析失败时继续处理下一件，补采失败时沿用旧记录。
        采集循环结束后尝试保存剩余商品。此时若已请求停止，优先报告停止，否则重新抛出采集或保存异常。
        """
        active_file_index = None
        if not self.task_folder:
            raise RuntimeError("未指定保存目录，无法采集")
        try:
            all_results: List[dict] = []
            grand_success = 0
            grand_fail = 0
            file_count = len(self.task_files)
            for fi, file_info in enumerate(self.task_files):
                if self.stop_event.is_set():
                    break
                active_file_index = fi
                self._emit_file_status(fi, "处理中", "running")
                fpath = file_info["path"]
                fname = os.path.basename(fpath)
                analysis_path = os.path.join(
                    self.task_folder, config.JSON_SUBDIR, config.JSON_ANALYSIS_DIR,
                    os.path.splitext(fname)[0] + '.json',
                )
                print(f"\n{'=' * 50}")
                print(f"[{fi + 1}/{file_count}] {fname}")
                targets = read_targets(fpath)
                json_url_groups, dup_count = group_targets_by_json_url(targets)
                total = len(json_url_groups)
                print(f"  共 {total} 个唯一商品（跳过 {dup_count} 个重复）")
                if total == 0:
                    print("  无商品，跳过")
                    self._emit_file_status(fi, "已跳过", "skipped")
                    continue
                saved = {}
                committed_rows = {}
                if os.path.exists(analysis_path):
                    with open(analysis_path, encoding="utf-8") as source:
                        existing = json.load(source)
                    if not isinstance(existing, list):
                        raise ValueError(f"汇总 JSON 格式错误，未覆盖：{analysis_path}")
                    try:
                        products = []
                        for row in existing:
                            products.append(Product.from_dict(
                                row, strict=True, keep_images=self.keep_description_images,
                                keep_tables=self.keep_description_tables,
                                description_ul=self.description_to_ul,
                            ))
                    except ProductDataError as exc:
                        raise ValueError(f"汇总 JSON 格式错误，未覆盖：{analysis_path}") from exc
                    original_rows = {}
                    duplicate_count = 0
                    cleaned_count = 0
                    for row, product in zip(existing, products):
                        key = network_utils.to_shopify_json_url(row["url"])
                        if key in original_rows:
                            previous_row = original_rows[key]
                            previous = dict(previous_row, url=network_utils.normalize_request_url(previous_row['url']))
                            current = dict(row, url=network_utils.normalize_request_url(row['url']))
                            if previous != current:
                                raise ValueError(f"汇总 JSON 同一商品记录内容冲突，未覆盖：{analysis_path}")
                            duplicate_count += 1
                            continue
                        original_rows[key] = row
                        # 原尺码可直接映射为标准序列，反向恢复网站原值只能补采。
                        if self.use_standard_sizes:
                            for dimension in product.options:
                                if is_size_name(dimension.name) and isinstance(dimension.values, list):
                                    dimension.values = standardize_size_values(dimension.values)
                                    product.option_counts[dimension.name] = dimension.count
                                    product.size_mode = 'standard'
                        saved[key] = product
                        committed_rows[key] = row
                        normalized = product.to_dict()
                        if needs_description_refresh(row, self.keep_description_images,
                                                     self.keep_description_tables):
                            # 待补采的图表无法从旧描述还原，忽略这些字段的差异以免提前覆盖原记录。
                            policy_fields = {'body_html', 'description_image_mode', 'description_table_mode'}
                            normalized = {name: value for name, value in normalized.items()
                                          if name not in policy_fields}
                            original = {name: value for name, value in row.items()
                                        if name not in policy_fields}
                        else:
                            original = row
                        if normalized != original:
                            cleaned_count += 1
                    cleaned_count += duplicate_count
                    if cleaned_count:
                        save_json(list(saved.values()), analysis_path, keep_description_images=self.keep_description_images,
                                  keep_description_tables=self.keep_description_tables,
                                  description_to_ul=self.description_to_ul)
                        committed_rows = {key: product.to_dict() for key, product in saved.items()}
                        print(f"  已规范化或合并已有汇总数据 {cleaned_count} 条（标题/分类、商品链接/重复记录、描述、价格或颜色/尺码）")
                option_repairs = set()
                for url in json_url_groups:
                    if url not in saved:
                        continue
                    row = saved[url].to_dict()
                    if (needs_option_refresh(row, self.use_standard_sizes)
                            or needs_description_refresh(row, self.keep_description_images,
                                                         self.keep_description_tables)):
                        option_repairs.add(url)
                if option_repairs:
                    print(f"  选项明细/尺码模式/描述图片需要更新：{len(option_repairs)} 个商品将重新采集")
                todo = {url: group for url, group in json_url_groups.items()
                        if url not in saved or url in option_repairs}
                print(f"  断点续传: 已保存 {total - len(todo)} 个商品")
                if not todo:
                    all_results.extend(committed_rows[key] for key in json_url_groups if key in committed_rows)
                    self._emit_file_status(fi, "已完成", "success")
                    continue
                pending = {}
                last_flush_at = time.monotonic()

                class PendingFlushError(RuntimeError):
                    """批量刷盘失败，不能继续推进当前域名。"""

                def flush_pending(force=False):
                    """在达到数量或时间阈值时合并待保存商品并原子写入，force 可跳过阈值检查。

                    优先按本轮输入顺序写入，再附上其他历史商品。仅在写入成功后更新已提交记录
                    并返回 True，未写入时返回 False，写入失败时抛出 PendingFlushError。
                    """
                    nonlocal saved, committed_rows, pending, last_flush_at
                    if not pending:
                        return False
                    if not force and len(pending) < FLUSH_EVERY \
                            and time.monotonic() - last_flush_at < FLUSH_INTERVAL:
                        return False
                    candidate = dict(saved)
                    candidate.update(pending)
                    ordered = [candidate[key] for key in json_url_groups if key in candidate]
                    ordered.extend(row for key, row in candidate.items() if key not in json_url_groups)
                    try:
                        save_json(ordered, analysis_path,
                                  keep_description_images=self.keep_description_images,
                                  keep_description_tables=self.keep_description_tables,
                                  description_to_ul=self.description_to_ul)
                    except Exception as exc:
                        raise PendingFlushError(f"批量保存汇总 JSON 失败：{exc}") from exc
                    batch_size = len(pending)
                    saved = candidate
                    committed_rows.update({key: product.to_dict() for key, product in pending.items()})
                    pending = {}
                    last_flush_at = time.monotonic()
                    print(f"  已批量保存 {len(committed_rows)} 个商品（本次写入 {batch_size} 条）")
                    return True

                def flush_pending_final():
                    """在文件完成、停止或异常后强制保存剩余商品，返回是否写入了新批次。"""
                    return flush_pending(force=True)

                self._emit_progress(0, len(todo), f"[{fi + 1}/{file_count}] 正在采集与解析 · {fname}")
                chrome = None
                success_count = 0
                fail_count = 0
                file_exception = None
                try:
                    for index, (json_url, group) in enumerate(todo.items(), 1):
                        if self.stop_event.is_set():
                            break
                        table_title = group["title"]
                        handle = self._handle_of_json_url(json_url)
                        self._emit_progress(index, len(todo), f"[{fi + 1}/{file_count}] {fname} · {table_title[:24]}")
                        print(f"  [{index}/{len(todo)}] {table_title} -> {os.path.relpath(analysis_path, self.task_folder)}")
                        if chrome is None:
                            chrome = create_browser(self.browser_path)
                            tab = chrome.latest_tab
                        status = 0
                        data = None
                        retried = False
                        while True:
                            if self.stop_event.is_set():
                                break
                            status, data = fetch_json(tab, json_url, stop_event=self.stop_event)
                            if self.stop_event.is_set():
                                break
                            if status == 200 and data:
                                break
                            failure = ('未监听到响应' if status == 0 else
                                       'HTTP 200，但无有效 JSON' if status == 200 else f'HTTP {status}')
                            if retried:
                                print(f"    {failure}，已重试一次，放弃：{json_url}")
                                break
                            retried = True
                            print(f"    {failure}，{TRANSIENT_RETRY_DELAY}秒后重试一次：{json_url}")
                            if self.stop_event.wait(TRANSIENT_RETRY_DELAY):
                                break
                        if self.stop_event.is_set():
                            break
                        if status == 200 and data:
                            try:
                                result = parse_product_object(
                                    data, url=group["original_url"],
                                    title=data["product"].get("title", ""), fennei=group["title"],
                                    skip_positions=self.skip_positions,
                                    use_standard_sizes=self.use_standard_sizes,
                                    keep_description_images=self.keep_description_images,
                                    keep_description_tables=self.keep_description_tables,
                                    description_to_ul=self.description_to_ul,
                                    md5=group.get("md5", ""),
                                    project_dir=self.task_folder,
                                )
                                pending[json_url] = result
                                success_count += 1
                                flush_pending()
                                print(f"    采集与解析成功: {handle}.json")
                            except PendingFlushError:
                                # 整批写入失败会影响多条记录，交给文件级异常处理。
                                raise
                            except Exception as exc:
                                print(f"    解析失败: {exc}")
                                fail_count += 1
                        else:
                            fail_count += 1
                            print(f"    采集失败（{failure}）：{json_url}")
                        if self.stop_event.wait(DELAY):
                            break
                except Exception as exc:
                    file_exception = exc
                    print(f"  当前文件采集异常: {exc}")
                    logger.log_exc()
                finally:
                    if chrome is not None:
                        print("  正在关闭浏览器...")
                        try:
                            chrome.quit()
                        except Exception as exc:
                            print(f"  关闭浏览器失败: {exc}")
                try:
                    flush_pending_final()
                except Exception as exc:
                    file_exception = file_exception or exc
                    print(f"  批量收尾保存失败: {exc}")
                all_results.extend(committed_rows[key] for key in json_url_groups if key in committed_rows)
                grand_success += success_count
                grand_fail += fail_count
                if self.stop_event.is_set():
                    self._emit_file_status(fi, "已停止", "stopped")
                    break
                if file_exception is not None:
                    self._emit_file_status(fi, "发生异常", "failed")
                    raise file_exception
                if fail_count > 0:
                    self._emit_file_status(fi, f"{fail_count} 个失败", "failed")
                else:
                    self._emit_file_status(fi, "已完成", "success")
            if self.stop_event.is_set() and active_file_index is not None:
                for pending_index in range(active_file_index + 1, len(self.task_files)):
                    self._emit_file_status(pending_index, "未处理", "waiting")
            final_text = f"总计：{grand_success} 成功，{grand_fail} 失败，{len(all_results)} 条数据"
            if self.stop_event.is_set():
                final_text = "任务已中断 · " + final_text
            self._emit_progress(grand_success + grand_fail, grand_success + grand_fail, final_text)
            print(f"\n{final_text}")
            return all_results
        except Exception as exc:
            print(f"发生异常: {exc}")
            logger.log_exc()
            if active_file_index is not None:
                self._emit_file_status(active_file_index, "发生异常", "failed")
            self._emit_progress(0, 0, f"任务异常：{exc}")
            raise
