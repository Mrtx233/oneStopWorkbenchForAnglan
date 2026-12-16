"""阶段 04.1 的商品图片下载入口。"""


def run(settings, stop, emit):
    """检查源 CSV 和目标站点参数，按配置的并发数执行图片下载并返回阶段状态。"""
    csv_path = settings.get('image_csv')
    wp_site = (settings.get('image_wp_site') or '').strip()
    workers = int(settings.get('image_workers', 8))
    if not csv_path:
        raise ValueError('请先选择阶段 04 导出的 WP CSV')
    if not wp_site:
        raise ValueError('请填写目标 WordPress 地址')
    from . import downloader
    return downloader.run_download(csv_path, wp_site, workers, stop, emit)
