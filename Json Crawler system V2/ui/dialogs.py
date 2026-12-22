"""工作台路径选择与参数快照。"""
import os
from pathlib import Path
import subprocess
import sys
from tkinter import filedialog, messagebox

from app.constants import PROXY_SERVER
from app.project_paths import REPO
from app.url_utils import detect_domain_from_filename
from app.user_settings import save_user_settings
from stages.price import MATCH_DIR, MERGED_DIR, RAW_DIR


def _parse_skip_images(text):
    """解析逗号分隔的跳图位置，支持中文逗号及负数倒序位置；空输入返回空列表，非法值或零位置抛出 ValueError。"""
    text = (text or '').strip()
    if not text:
        return []
    positions = []
    for part in text.replace('，', ',').split(','):
        token = part.strip()
        if not token:
            continue
        if token.startswith('-') and token[1:].isdecimal():
            value = -int(token[1:])
        elif token.isdecimal():
            value = int(token)
        else:
            raise ValueError(f'跳图位置必须是整数，例如 2,3 或 -1,-2：{token}')
        if value == 0:
            raise ValueError('跳图位置不能为 0，第一张用 1，最后一张用 -1')
        positions.append(value)
    return positions


class CrawlerDialogs:
    def show(self, index):
        """切换可见页面并更新导航选中态；进入商品采集或图片下载页时刷新对应文件列表。"""
        if self.current != index:
            self.panels[self.current].grid_remove()
        self.current = index
        panel = self.panels[index]
        if not panel.winfo_manager():
            panel.grid(row=0, column=0, sticky='nsew')
        for i, button in self.nav.items():
            button.set_selected(i == index)
        if index == 2:
            self.refresh_files()
        elif index == 5:
            self.refresh_wp_csv()

    def refresh_wp_csv(self, force_latest=False):
        """扫描项目目录中的 WP 导出 CSV，并按需将图片下载输入更新为最新文件。"""
        project = Path(self.project.get()).expanduser()
        candidates = []
        for folder in (project / MATCH_DIR, project / RAW_DIR, project / MERGED_DIR, project):
            if folder.is_dir():
                candidates.extend(path for path in folder.glob('wp-*.csv')
                                  if path.is_file() and '-imageOK-' not in path.stem)
        candidates = list(dict.fromkeys(candidates))
        if not candidates:
            if not self.image_csv.get().strip():
                self.status.set('未找到 WP 导出 CSV；可手动选择文件')
            return
        latest = max(candidates, key=lambda path: path.stat().st_mtime)
        selected = Path(self.image_csv.get()).expanduser() if self.image_csv.get().strip() else None
        if force_latest or selected is None or not selected.is_file():
            self.image_csv.set(str(latest.resolve()))
        self.status.set(f'找到 {len(candidates)} 个 WP 导出文件，最新：{latest.name}')

    def sync_image_wp_site(self, *_):
        """根据 CSV 文件名推断 WordPress 域名并自动填充目标地址，同时保留用户手动修改的地址。"""
        source = self.image_csv.get().strip()
        if source == getattr(self, '_image_domain_source', None):
            return
        self._image_domain_source = source
        previous_auto_site = getattr(self, '_image_auto_wp_site', '')
        if previous_auto_site and self.image_wp_site.get().strip() == previous_auto_site:
            self.image_wp_site.set('')
        self._image_auto_wp_site = ''
        domain = detect_domain_from_filename(source)
        if domain:
            site = f'https://{domain}/'
            self.image_wp_site.set(site)
            self._image_auto_wp_site = site
            self.append_log(f'已从文件名识别域名，自动填入 WordPress 地址：{site}\n')

    def browse_image_csv(self):
        """打开文件选择框并将用户选中的 WP CSV 路径写入图片下载设置。"""
        path = filedialog.askopenfilename(
            initialdir=self.project.get(), filetypes=[('WP CSV', 'wp-*.csv'), ('CSV', '*.csv')],
        )
        if path:
            self.image_csv.set(path)

    def refresh_paths(self):
        """清除过期的数据预览和统计，并同步预览空态提示。"""
        self.preview.delete(*self.preview.get_children())
        self._sync_preview_hint()
        self.stats.set('')

    def on_setting_changed(self):
        """响应界面参数变更以清空旧预览，并在任务运行时标记新设置将在下轮生效。"""
        self.refresh_paths()
        if self.busy and self.active_settings:
            self.lock_text.set(self._lock_summary(self.active_settings) + '  ·  已改，下轮生效')

    def refresh_files(self):
        """刷新项目 Json 目录中的商品链接文件列表，过滤索引、恢复文件及被 CSV 替代的旧 JSON。"""
        self.product_files.delete(0, 'end')
        folder = Path(self.project.get()) / 'Json'
        if not folder.is_dir():
            self._sync_file_hint()
            return
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() not in ('.csv', '.json') or not path.is_file():
                continue
            if path.name in ('links_index.csv', 'links_index.json') or '.recovery-' in path.name:
                continue
            if path.suffix.lower() == '.json' and (folder / (path.stem + '.csv')).exists():
                continue
            self.product_files.insert('end', path.name)
        self._sync_file_hint()

    def browse_project(self):
        """打开项目目录选择框，并在用户确认后更新项目路径。"""
        path = filedialog.askdirectory(initialdir=self.project.get() or str(REPO))
        if path:
            self.project.set(path)

    def browse_price_dir(self):
        """打开价格处理输入目录选择框，并在用户确认后更新输入路径。"""
        path = filedialog.askdirectory(initialdir=self.project.get())
        if path:
            self.price_input.set(path)

    def browse_price_file(self):
        """打开 CSV 文件选择框，并在用户确认后更新价格处理输入路径。"""
        path = filedialog.askopenfilename(initialdir=self.project.get(), filetypes=[('CSV', '*.csv')])
        if path:
            self.price_input.set(path)

    def open_folder(self, path):
        """用系统文件管理器打开现有目录；目录不存在或打开失败时显示提示。"""
        folder = Path(path)
        if not folder.is_dir():
            messagebox.showinfo('提示', '目录尚未生成')
            return
        folder = str(folder.resolve())
        try:
            if os.name == 'nt':
                os.startfile(folder)
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', folder])
            else:
                subprocess.Popen(['xdg-open', folder])
        except OSError as exc:
            messagebox.showerror('无法打开目录', str(exc))

    def settings(self):
        """读取各页输入并返回任务设置快照，供控制器传给子进程。

        校验项目路径是否为空、页数、颜色上限、补图数量、跳图位置及定价规则，校验失败时抛出 ValueError。
        切分份数和图片下载并发数保留为文本，交由后续流程校验或转换。
        """
        project = self.project.get().strip()
        if not project:
            raise ValueError('请选择项目目录')
        pages = self.pages.get().strip()
        if pages and (not pages.isdecimal() or int(pages) < 1):
            raise ValueError('每分类最大页数必须为正整数，或留空')
        option_limits = {}
        value = self.option_limits['Color'].get().strip()
        if value:
            if not value.isdecimal() or int(value) < 1:
                raise ValueError('Color 上限必须为正整数，或留空')
            option_limits['Color'] = int(value)
        gallery_limit_text = self.gallery_image_limit.get().strip()
        if gallery_limit_text and not gallery_limit_text.isdecimal():
            raise ValueError('无颜色补图数必须是 0 或更大的整数')
        gallery_image_limit = int(gallery_limit_text) if gallery_limit_text else 4
        image_csv = self.image_csv.get().strip()
        image_wp_site = self.image_wp_site.get().strip().rstrip('/')
        image_workers_text = self.image_workers.get().strip()
        from stages.price import pricing_config as pricing
        rules = pricing.resolve_rules(self.price_spread_percent.get().strip(),
                                      self.window_lower.get().strip(),
                                      self.window_upper.get().strip())
        skip_image_positions = _parse_skip_images(self.skip_images.get())
        return {
            'project': str(Path(project).resolve()),
            'categories': self.categories.get('1.0', 'end').strip(),
            'max_pages': int(pages) if pages else 0,
            'xpath': self.xpath.get().strip(),
            'skip_image_positions': skip_image_positions,
            'use_standard_sizes': bool(self.use_standard_sizes.get()),
            'keep_description_images': bool(self.keep_description_images.get()),
            'keep_description_tables': bool(self.keep_description_tables.get()),
            'description_to_ul': bool(self.description_to_ul.get()),
            'browser_path': self.browser_path.strip() or None,
            'include_other_options': bool(self.include_other_options.get()),
            'price_input': self.price_input.get().strip(),
            'price_spread_percent': str(rules.spread_percent),
            'window_lower': str(rules.window_lower),
            'window_upper': str(rules.window_upper),
            'make_raw_prices': bool(self.make_raw_prices.get()),
            'match_prices': bool(self.match_prices.get()),
            'option_limits': option_limits,
            'color_images_only': bool(self.color_images_only.get()),
            'gallery_image_limit': gallery_image_limit,
            'options': [name for name, var in [('Color', self.color), ('Size', self.size)] if var.get()],
            'split_mode': self.split_mode.get(),
            'split_parts': self.split_parts.get().strip(),
            'split_price_col': self.split_price_col.get().strip(),
            'split_overwrite': bool(self.split_overwrite.get()),
            'image_csv': image_csv,
            'image_wp_site': image_wp_site,
            'image_workers': image_workers_text,
        }

    def _lock_summary(self, settings):
        """把任务设置快照格式化为底栏可读摘要并返回摘要文本。"""
        limits = settings.get('option_limits') or {}
        pages = settings.get('max_pages') or '不限'
        proxy = PROXY_SERVER
        skip = settings.get('skip_image_positions') or []
        skip_text = ','.join(str(n) for n in skip) if skip else '不跳'
        gallery = ('拆色仅色图' if settings.get('color_images_only') else
                   f'无色补{settings.get("gallery_image_limit", 4)}张')
        flows = '+'.join(name for name, on in (('原价', settings.get('make_raw_prices', False)),
                                               ('匹配', settings.get('match_prices', True))) if on) or '仅导出'
        return (
            f'本轮：页{pages} · {proxy} · '
            f'颜色{limits.get("Color", "不限")} · {gallery} · '
            f'尺码{"标准" if settings.get("use_standard_sizes", False) else "网站原值"} · '
            f'描述图{"保留" if settings.get("keep_description_images", False) else "删除"} · '
            f'表格{"保留" if settings.get("keep_description_tables", False) else "删除"} · '
            f'描述转列表{"开" if settings.get("description_to_ul", False) else "关"} · '
            f'其他维度{"开" if settings.get("include_other_options", False) else "关"} · '
            f'跳图{skip_text} · 价差{settings.get("price_spread_percent", "30")}% · '
            f'窗口[{settings.get("window_lower", "0.75")}~{settings.get("window_upper", "1.25")}] · '
            f'产出{flows}'
        )

    def persist_settings(self, settings):
        """保存下次启动时恢复的项目目录、功能选项和浏览器路径。"""
        save_user_settings({
            'last_project': settings.get('project', ''),
            'use_standard_sizes': settings.get('use_standard_sizes', False),
            'keep_description_images': settings.get('keep_description_images', False),
            'keep_description_tables': settings.get('keep_description_tables', False),
            'description_to_ul': settings.get('description_to_ul', False),
            'include_other_options': settings.get('include_other_options', False),
            'gallery_image_limit': settings.get('gallery_image_limit', 4),
            'browser_path': settings.get('browser_path') or '',
        })
