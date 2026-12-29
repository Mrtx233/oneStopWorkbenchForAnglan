"""下载 WooCommerce 商品图片并生成替换图片地址后的 CSV。"""
import csv
from datetime import datetime
import hashlib
import mimetypes
from pathlib import Path
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit

import requests

try:
    from PIL import Image
    from io import BytesIO
except ImportError:
    Image = None
    BytesIO = None


IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.tif', '.tiff', '.avif'}
RETRYABLE_STATUS = {408, 425, 429}
# 新下载的图片统一输出为该尺寸（历史缓存文件按原样复用，不重新处理）。
TARGET_IMAGE_SIZE = (600, 600)
# Pillow 9+ 推荐 Image.Resampling.LANCZOS；旧版本退回模块级常量；未安装 Pillow 时为 None。
if Image is not None:
    try:
        _LANCZOS = Image.Resampling.LANCZOS
    except AttributeError:
        _LANCZOS = Image.LANCZOS
else:
    _LANCZOS = None


def split_image_values(value):
    """按逗号拆分图片列，去掉首尾空白和空项，保留原顺序。"""
    return [part.strip() for part in re.split(r'\s*,\s*', value or '') if part.strip()]


def split_urls(value):
    """提取图片列中使用 HTTP 或 HTTPS 协议的地址。"""
    return [part for part in split_image_values(value)
            if urlsplit(part).scheme.lower() in {'http', 'https'}]


def _to_rgb(image):
    """将任意模式图片转为 RGB；带透明通道的图片按白色背景合成。"""
    if image.mode in {'RGBA', 'LA', 'P'}:
        rgba = image.convert('RGBA')
        background = Image.new('RGB', rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel('A'))
        return background
    if image.mode != 'RGB':
        return image.convert('RGB')
    return image


def _fit_to_square(image, size=TARGET_IMAGE_SIZE):
    """等比缩放到目标框内（小图会被放大），剩余区域用白色居中填充，返回恰好 size 的 RGB 图片。"""
    target_w, target_h = size
    width, height = image.size
    if width <= 0 or height <= 0:
        raise ValueError('图片尺寸无效')
    scale = min(target_w / width, target_h / height)
    new_w = max(1, min(target_w, round(width * scale)))
    new_h = max(1, min(target_h, round(height * scale)))
    if (new_w, new_h) != (width, height):
        image = image.resize((new_w, new_h), _LANCZOS)
    canvas = Image.new('RGB', size, (255, 255, 255))
    canvas.paste(image, ((target_w - new_w) // 2, (target_h - new_h) // 2))
    return canvas


def _image_data(content, content_type, url):
    """返回图片字节和扩展名。有 Pillow 时校验图片并统一为 600×600 的 JPEG，透明区域填白。

    输出尺寸固定为 TARGET_IMAGE_SIZE：先等比缩放使整张图落入目标框内，再白色居中补齐空白。
    缺少 Pillow 时保留原始字节，根据响应类型或网址后缀推断格式，无法识别则抛出 ValueError。
    """
    if Image is not None:
        try:
            image = Image.open(BytesIO(content))
            image.load()
            image = _fit_to_square(_to_rgb(image))
            output = BytesIO()
            image.save(output, format='JPEG', quality=90)
            return output.getvalue(), '.jpg'
        except Exception as exc:
            raise ValueError('响应内容不是有效图片') from exc

    media_type = (content_type or '').split(';', 1)[0].strip().lower()
    extension = mimetypes.guess_extension(media_type) if media_type.startswith('image/') else None
    if extension == '.jpe':
        extension = '.jpg'
    if extension not in IMAGE_EXTENSIONS:
        suffix = Path(urlsplit(url).path).suffix.lower()
        extension = suffix if suffix in IMAGE_EXTENSIONS else None
    if extension is None:
        raise ValueError(f'无法识别图片格式 ({media_type or "unknown"})')
    return content, extension


def _atomic_csv(path, fieldnames, rows):
    """按指定列顺序将数据写入带 BOM 的临时 CSV，写完再替换目标文件。"""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8-sig', newline='',
                                         dir=path.parent, suffix='.tmp', delete=False) as handle:
            temp_path = Path(handle.name)
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(rows)
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def run_download(csv_path, wp_site, workers, stop, emit):
    """并发下载或复用本地图片，将成功项的地址改写到新 CSV 中，不向 WordPress 上传文件。

    目标地址按运行当月的上传目录生成。失败或因停止而跳过的项保留原地址，只有失败项计入清单。
    收到停止请求后仍写出新 CSV 并返回 stopped，否则根据是否有下载失败返回 partial 或 success。
    """
    source = Path(csv_path).expanduser().resolve()
    if not source.is_file() or source.suffix.lower() != '.csv':
        raise ValueError(f'WP CSV 文件不存在或格式不正确：{source}')
    parts = urlsplit(wp_site)
    if parts.scheme.lower() != 'https' or not parts.netloc:
        raise ValueError('WordPress 地址必须是有效的 https:// 地址')

    with source.open('r', encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        fields = reader.fieldnames or []
        if 'Images' not in fields:
            raise ValueError(f'CSV 缺少 Images 列；现有列：{fields}')
        rows = [{key: value or '' for key, value in row.items() if key is not None}
                for row in reader]

    urls = list(dict.fromkeys(url for row in rows for url in split_urls(row.get('Images', ''))))
    now = datetime.now()
    upload_path = f'{wp_site.rstrip("/")}/wp-content/uploads/{now:%Y/%m}/'
    image_dir = source.with_name(f'{source.stem}-images')
    image_dir.mkdir(parents=True, exist_ok=True)
    output = source.with_name(f'{source.stem}-imageOK-{now:%Y%m%d_%H%M%S}.csv')
    emit('log', text=f'读取 {len(rows)} 行，提取到 {len(urls)} 个唯一图片地址')
    emit('log', text=f'图片目录：{image_dir}')
    emit('log', text=f'目标上传路径：{upload_path}')

    url_map = {}
    failures = {}

    def download(url):
        """复用按网址散列命名的非空缓存，未命中时下载图片并对暂时性错误重试。

        返回原地址、目标地址和错误信息，失败时目标地址为 None。
        """
        digest = hashlib.md5(url.encode('utf-8')).hexdigest()
        existing = next((path for path in image_dir.glob(digest + '.*')
                         if path.is_file() and path.stat().st_size > 0), None)
        for empty_file in image_dir.glob(digest + '.*'):
            if empty_file.is_file() and empty_file.stat().st_size == 0:
                empty_file.unlink(missing_ok=True)
        if existing:
            return url, upload_path + existing.name, None
        last_error = None
        for attempt in range(1, 4):
            if stop.is_set():
                return url, None, '已停止'
            try:
                response = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=40)
                if response.status_code != 200:
                    last_error = f'HTTP {response.status_code}'
                    if response.status_code not in RETRYABLE_STATUS and response.status_code < 500:
                        break
                    if attempt < 3:
                        time.sleep(attempt * 2)
                        continue
                    break
                data, extension = _image_data(response.content, response.headers.get('Content-Type', ''), url)
                filename = digest + extension
                target = image_dir / filename
                temp_path = None
                try:
                    with tempfile.NamedTemporaryFile('wb', dir=image_dir, suffix='.part', delete=False) as handle:
                        temp_path = Path(handle.name)
                        handle.write(data)
                    temp_path.replace(target)
                finally:
                    if temp_path is not None:
                        temp_path.unlink(missing_ok=True)
                return url, upload_path + filename, None
            except (requests.RequestException, ValueError, OSError) as exc:
                last_error = str(exc)
                if isinstance(exc, ValueError):
                    break
                if attempt < 3:
                    time.sleep(attempt * 2)
        return url, None, last_error or '下载失败'

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(download, url) for url in urls]
        for current, future in enumerate(as_completed(futures), 1):
            url, replacement, error = future.result()
            if replacement:
                url_map[url] = replacement
            elif error != '已停止':
                failures[url] = error
            emit('progress', current=current, total=len(urls),
                 text=f'图片 {current}/{len(urls)}：' + ('完成' if replacement else error or '已停止'))

    for row in rows:
        row['Images'] = ', '.join(url_map.get(value, value)
                                  for value in split_image_values(row.get('Images', '')))
    _atomic_csv(output, fields, rows)

    if failures:
        failed_images = image_dir / 'failed_images.txt'
        failed_images.write_text('\n'.join(failures), encoding='utf-8')
        for url, error in failures.items():
            emit('log', text=f'下载失败：{url}（{error}）')
        if 'SKU' in fields:
            failed_set = set(failures)
            skus = list(dict.fromkeys(
                str(row.get('Parent') or row.get('SKU') or '').strip()
                for row in rows
                if any(url in failed_set for url in split_urls(row.get('Images', '')))
                and str(row.get('Parent') or row.get('SKU') or '').strip()
            ))
            (image_dir / 'failed_skus.txt').write_text('\n'.join(skus), encoding='utf-8-sig')
        else:
            (image_dir / 'failed_skus.txt').unlink(missing_ok=True)
        emit('log', text=f'{len(failures)} 个图片地址未能下载，清单：{failed_images}')
    else:
        (image_dir / 'failed_images.txt').unlink(missing_ok=True)
        (image_dir / 'failed_skus.txt').unlink(missing_ok=True)

    emit('log', text=f'新 WP CSV：{output}')
    emit('log', text=f'下载完成：成功 {len(url_map)}，失败 {len(failures)}')
    emit('artifact', path=str(image_dir), text='下载图片目录')
    emit('artifact', path=str(output), text='图片链接替换后的 WP CSV')
    if stop.is_set():
        return 'stopped'
    return 'partial' if failures else 'success'
