# -*- coding: utf-8 -*-
"""功能 9：图片下载（从 CSV 的 Images 列下载图片，并替换为 WordPress 上传路径）。

独立实现，不复用外部 Image Downloader.py 的代码。流程：
  1. 读取 CSV，校验存在 Images 列
  2. 提取 Images 列中的图片 URL（逗号分隔），去重保序
  3. 多线程并发下载，统一转 JPEG（透明图白底、非 RGB 转 RGB）
  4. 下载失败的 URL 写 failed_images.txt，对应商品 SKU 写 failed_skus.txt
  5. 把成功下载的链接替换为 WordPress 上传路径，另存新 CSV
"""

import hashlib
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from io import BytesIO
from pathlib import Path
import threading

import pandas as pd
import requests

try:
    from PIL import Image
    _PIL_OK = True
except ImportError:
    Image = None
    _PIL_OK = False

if _PIL_OK:
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass

from ..utils import clean_cell, strip_quotes

# 可重试的 HTTP 状态码：临时性错误才值得退避重试，404/403 等永久错误直接放弃。
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}
# 图片统一转 JPEG 时的质量。
JPEG_QUALITY = 90


def _to_jpeg_bytes(raw_bytes):
    """把下载到的图片字节统一转成 JPEG 字节，返回 (jpeg_bytes, 是否转换)。

    已是 JPEG/JPG 且 RGB/L 模式则原样返回（不重编码，避免质量损失）；
    PNG/WebP/GIF 等其它格式转 JPEG，透明通道用白底合成；转换失败返回 (None, False)。
    """
    if Image is None:
        return raw_bytes, False
    try:
        img = Image.open(BytesIO(raw_bytes))
        fmt = (img.format or "").upper()
        if fmt in ("JPEG", "JPG") and img.mode in ("RGB", "L"):
            return raw_bytes, False
        img.load()
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel("A"))
            img = background
        else:
            img = img.convert("RGB")
        output = BytesIO()
        img.save(output, format="JPEG", quality=JPEG_QUALITY)
        return output.getvalue(), True
    except Exception:
        return None, False


def _safe_filename(url):
    """以 URL 的 MD5 作为本地文件名，扩展名统一 .jpg（幂等、可断点续传）。"""
    return hashlib.md5(url.encode("utf-8")).hexdigest() + ".jpg"


def _extract_domain_from_name(filename):
    """从文件名中提取主域名（如 slatetide.com），用于自动填充 WordPress 站点。"""
    base = os.path.basename(filename)
    m = re.search(r"([a-zA-Z0-9]+(\.[a-zA-Z]{2,})+)", base)
    return m.group(1) if m else None


def download_images(csv_file, wp_site, workers=20, retry_rounds=1, retry_wait=5,
                    max_attempts=3, log=print):
    """下载 CSV 的 Images 列图片并替换链接，返回处理统计 dict。

    参数:
        csv_file      : 源 CSV 路径
        wp_site       : WordPress 站点地址（自动补齐末尾斜杠）
        workers       : 并发线程数
        retry_rounds  : 首轮结束后对失败项自动补采的轮数
        retry_wait    : 每轮补采前的等待秒数
        max_attempts  : 单张图片首轮最大尝试次数
    """
    csv_path = Path(strip_quotes(str(csv_file)))
    wp_site = wp_site.rstrip("/") + "/"

    # --- 1. 建目录与输出路径 ---
    now = datetime.now()
    year_month = f"{now.year}/{now.month:02d}"
    wp_upload_path = f"{wp_site}wp-content/uploads/{year_month}/"

    csv_dir = csv_path.parent
    base_name = csv_path.stem
    image_dir = csv_dir / f"{base_name}-images"
    image_dir.mkdir(exist_ok=True)

    timestamp = now.strftime("%Y%m%d_%H%M%S")
    new_csv_path = csv_dir / f"{base_name}-imageOK-{timestamp}.csv"
    failed_txt = image_dir / "failed_images.txt"
    failed_sku_txt = image_dir / "failed_skus.txt"

    log(f"图片目录: {image_dir}")
    log(f"图片URL路径格式: {wp_upload_path}")

    # --- 2. 读 CSV ---
    df = pd.read_csv(csv_path, dtype=str, encoding="utf-8-sig").fillna("")
    log(f"CSV 行数: {len(df)}")
    if "Images" not in df.columns:
        raise ValueError(f"CSV 中不存在 Images 列，现有列: {df.columns.tolist()}")

    # --- 3. 提取并去重 URL ---
    all_urls = []
    for imgs in df["Images"]:
        if not imgs:
            continue
        for url in re.split(r"\s*,\s*", imgs):
            url = url.strip()
            if url.startswith("http"):
                all_urls.append(url)
    all_urls = list(dict.fromkeys(all_urls))
    log(f"提取到图片数量: {len(all_urls)}")

    if not all_urls:
        log("没有发现图片链接")
        return {"csv": csv_path, "total": 0, "success": 0, "failed": 0,
                "new_csv": new_csv_path, "image_dir": image_dir}

    # --- 4. 多线程下载（含补采） ---
    lock = threading.Lock()
    wp_url_map = {}
    failed_urls = []

    def download_one(index, total, url):
        filename = _safe_filename(url)
        save_path = image_dir / filename
        wp_url = wp_upload_path + filename

        if save_path.exists():
            with lock:
                wp_url_map[url] = wp_url
            log(f"[{index}/{total}] 已存在: {filename}")
            return True

        for attempt in range(1, max_attempts + 1):
            if attempt > 1:
                time.sleep(2 * (attempt - 1))
            try:
                r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
                if r.status_code == 200:
                    jpg_bytes, converted = _to_jpeg_bytes(r.content)
                    if jpg_bytes is None:
                        log(f"[{index}/{total}] 内容非有效图片，放弃: {url}")
                        break
                    with open(save_path, "wb") as f:
                        f.write(jpg_bytes)
                    with lock:
                        wp_url_map[url] = wp_url
                    log(f"[{index}/{total}] {'已转 jpg' if converted else '下载成功'}: {filename}")
                    return True
                if r.status_code in RETRYABLE_STATUS:
                    log(f"[{index}/{total}] 临时错误 {r.status_code}，稍后重试")
                else:
                    log(f"[{index}/{total}] 状态码 {r.status_code}（不可重试），放弃")
                    break
            except Exception as exc:
                log(f"[{index}/{total}] 网络异常: {exc}")

        with lock:
            failed_urls.append(url)
        log(f"[{index}/{total}] 本轮失败，已记入待重试清单")
        return False

    def run_batch(urls):
        total = len(urls)
        success = fail = 0
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(download_one, i, total, u)
                       for i, u in enumerate(urls, 1)]
            for future in as_completed(futures):
                if future.result():
                    success += 1
                else:
                    fail += 1
        return success, fail

    success_count, fail_count = run_batch(all_urls)
    log(f"首轮完成 - 成功: {success_count}, 失败: {fail_count}")

    for round_no in range(1, max(0, retry_rounds) + 1):
        if not failed_urls:
            break
        pending = list(failed_urls)
        failed_urls.clear()
        if retry_wait:
            log(f"\n补采第 {round_no}/{retry_rounds} 轮：{len(pending)} 张，等待 {retry_wait} 秒...")
            time.sleep(retry_wait)
        ok, bad = run_batch(pending)
        success_count += ok
        fail_count = bad
        log(f"补采第 {round_no} 轮完成 - 成功: {ok}, 仍失败: {bad}")

    log(f"\n下载完成 - 成功: {success_count}, 失败: {fail_count}")

    # --- 5. 保存失败清单 ---
    if failed_urls:
        failed_txt.write_text("\n".join(failed_urls) + "\n", encoding="utf-8")
        log(f"失败图片数量: {len(failed_urls)}，已保存到: {failed_txt}")
        _save_failed_skus(df, set(failed_urls), failed_sku_txt, log)
    else:
        log("所有图片下载成功")

    # --- 6. 替换链接并另存新 CSV ---
    new_images = []
    for imgs in df["Images"]:
        if not imgs:
            new_images.append("")
            continue
        parts = []
        for url in re.split(r"\s*,\s*", imgs):
            url = url.strip()
            if not url:
                continue
            parts.append(wp_url_map.get(url, url))
        new_images.append(", ".join(parts))
    df["Images"] = new_images
    df.to_csv(new_csv_path, index=False, encoding="utf-8-sig")
    log(f"新 CSV 文件: {new_csv_path}")

    return {"csv": csv_path, "total": len(all_urls), "success": success_count,
            "failed": fail_count, "new_csv": new_csv_path, "image_dir": image_dir}


def _save_failed_skus(df, failed_set, failed_sku_txt, log):
    """把有图片下载失败的商品 SKU 写入清单（每行一个，保序去重）。"""
    if "SKU" not in df.columns:
        log("CSV 中不存在 SKU 列，跳过失败 SKU 清单生成")
        return

    skus = []
    for _, row in df.iterrows():
        imgs = clean_cell(row.get("Images", ""))
        if not imgs:
            continue
        urls = [u.strip() for u in re.split(r"\s*,\s*", imgs)]
        if not any(u in failed_set for u in urls):
            continue
        sku = str(row.get("Parent", "") or "").strip()
        if not sku:
            sku = str(row.get("SKU", "") or "").strip()
        if sku:
            skus.append(sku)

    skus = list(dict.fromkeys(skus))
    with open(failed_sku_txt, "w", encoding="utf-8-sig") as f:
        for sku in skus:
            f.write(sku + "\n")
    log(f"失败商品 SKU 数量: {len(skus)}，已保存到: {failed_sku_txt}")
