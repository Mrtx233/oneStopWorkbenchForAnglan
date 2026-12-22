"""工作台界面搭建。"""
from collections import deque
import tkinter as tk
from tkinter import ttk

from app.project_paths import default_project_dir
from app.user_settings import load_user_settings
from app.controller import Controller
from .glass import CONTROL_SLICE, indicator_image, rounded_image
from .theme import (
    BG, DANGER, DANGER_BG, DANGER_HOVER, DANGER_PRESSED,
    DISABLED_BG, DISABLED_FG, FOCUS, HOVER, INPUT_BG, LINE, MONO_CANDIDATES,
    MUTED, PRESSED, PRIMARY, PRIMARY_FG, PRIMARY_HOVER, PRIMARY_PRESSED, RAISED,
    SCROLL, SCROLL_HOVER, SELECTION_BG, SELECTION_FG, SOFT, SURFACE,
    TEXT, UI_CANDIDATES, choose_font,
)


class CrawlerBuild:
    def __init__(self, root):
        """初始化主窗口、控制器和界面状态变量，并注册设置变更、关闭及事件轮询回调。"""
        self.root = root
        root.title('Anglan · 采集工作台')
        root.geometry('1200x800')
        root.minsize(1080, 760)
        self.controller = Controller()
        self.current = 1
        self.closing = False
        self.busy = False
        self.active_settings = None
        self.logs = deque(maxlen=6000)
        self.log_window = None
        self.log_text = None
        saved_settings = load_user_settings()
        self.browser_path = str(saved_settings.get('browser_path') or '')
        self.project = tk.StringVar(value=default_project_dir())
        self.pages = tk.StringVar(value='')
        self.xpath = tk.StringVar()
        self.skip_images = tk.StringVar(value='')
        self.use_standard_sizes = tk.BooleanVar(
            value=saved_settings.get('use_standard_sizes', False) is True,
        )
        self.keep_description_images = tk.BooleanVar(
            value=saved_settings.get('keep_description_images', False) is True,
        )
        self.keep_description_tables = tk.BooleanVar(
            value=saved_settings.get('keep_description_tables', False) is True,
        )
        self.description_to_ul = tk.BooleanVar(
            value=saved_settings.get('description_to_ul', False) is True,
        )
        self.price_input = tk.StringVar()
        self.price_spread_percent = tk.StringVar(value='30')
        self.window_lower = tk.StringVar(value='0.75')
        self.window_upper = tk.StringVar(value='1.25')
        self.make_raw_prices = tk.BooleanVar(value=False)
        self.match_prices = tk.BooleanVar(value=True)
        self.color = tk.BooleanVar(value=True)
        self.size = tk.BooleanVar(value=True)
        self.include_other_options = tk.BooleanVar(
            value=saved_settings.get('include_other_options', False) is True,
        )
        self.color_images_only = tk.BooleanVar(value=False)
        saved_gallery_limit = str(saved_settings.get('gallery_image_limit', 4)).strip()
        if not saved_gallery_limit.isdecimal():
            saved_gallery_limit = '4'
        self.gallery_image_limit = tk.StringVar(value=saved_gallery_limit)
        self.option_limits = {'Color': tk.StringVar(value='')}
        self.split_mode = tk.StringVar(value='parts')
        self.split_parts = tk.StringVar(value='2')
        self.split_price_col = tk.StringVar(value='price1')
        self.split_overwrite = tk.BooleanVar(value=True)
        self.image_csv = tk.StringVar()
        self.image_wp_site = tk.StringVar()
        self.image_workers = tk.StringVar(value='8')
        self.status = tk.StringVar(value='就绪')
        self.lock_text = tk.StringVar(value='')
        self.stats = tk.StringVar(value='')
        self.buttons = []
        self._styles()
        self._build()
        for var in (self.project, self.pages, self.xpath, self.skip_images, self.use_standard_sizes,
                    self.keep_description_images, self.keep_description_tables,
                    self.description_to_ul,
                    self.price_input, self.price_spread_percent,
                    self.window_lower, self.window_upper,
                    self.make_raw_prices, self.match_prices,
                    self.color, self.size, self.include_other_options,
                    self.color_images_only, self.gallery_image_limit, *self.option_limits.values(),
                    self.split_mode, self.split_parts, self.split_price_col, self.split_overwrite,
                    self.image_csv, self.image_wp_site, self.image_workers):
            var.trace_add('write', lambda *_: self.on_setting_changed())
        self.image_csv.trace_add('write', self.sync_image_wp_site)
        self.refresh_paths()
        self.show(1)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.after(100, self.poll)

    def _styles(self):
        """配置窗口的 ttk 主题、控件配色、字体和图像样式。"""
        self.ui_family = choose_font(self.root, UI_CANDIDATES)
        self.mono_family = choose_font(self.root, MONO_CANDIDATES)
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', font=(self.ui_family, 10), background=SURFACE, foreground=TEXT)
        style.configure('TFrame', background=SURFACE)
        style.configure('TLabel', background=SURFACE, foreground=TEXT)
        style.configure('H.TLabel', font=(self.ui_family, 24), foreground=TEXT)
        style.configure('Muted.TLabel', font=(self.ui_family, 10), foreground=MUTED)
        style.configure('Section.TLabel', font=(self.ui_family, 11, 'bold'), foreground=TEXT)
        style.configure('Status.TLabel', font=(self.ui_family, 10), foreground=TEXT)
        self._theme_images = []
        for name, kind, prefix in (('TCheckbutton', 'check', 'Checkbutton'),
                                   ('TRadiobutton', 'radio', 'Radiobutton')):
            images = [indicator_image(self.root, kind=kind, **state) for state in (
                {}, {'selected': True}, {'disabled': True},
                {'selected': True, 'disabled': True}, {'focused': True},
                {'selected': True, 'focused': True},
            )]
            self._theme_images.extend(images)
            element = 'Workbench.' + prefix + '.indicator'
            style.element_create(element, 'image', images[0],
                                 ('disabled', 'selected', images[3]), ('disabled', images[2]),
                                 ('focus', 'selected', images[5]), ('focus', images[4]),
                                 ('active', 'selected', images[5]), ('active', images[4]),
                                 ('selected', images[1]), sticky='')
            style.layout(name, [(prefix + '.padding', {'sticky': 'nsew', 'children': [
                (element, {'side': 'left', 'sticky': ''}),
                (prefix + '.label', {'side': 'left', 'sticky': 'nsw'}),
            ]})])
            style.configure(name, background=SURFACE, foreground=TEXT, padding=(0, 4))
            style.map(name, background=[('active', SURFACE)],
                      foreground=[('disabled', MUTED), ('active', TEXT)])

        palettes = {
            'TButton': (RAISED, LINE, HOVER, PRESSED, SOFT, LINE, TEXT, DISABLED_FG),
            'Primary.TButton': (PRIMARY, PRIMARY, PRIMARY_HOVER, PRIMARY_PRESSED,
                                DISABLED_BG, LINE, PRIMARY_FG, DISABLED_FG),
            'Danger.TButton': (DANGER_BG, DANGER_BG, DANGER_HOVER, DANGER_PRESSED,
                               SOFT, LINE, DANGER, DISABLED_FG),
        }
        for name, (fill, edge, hover, pressed, disabled, disabled_edge, fg, disabled_fg) in palettes.items():
            images = [rounded_image(self.root, color, outline) for color, outline in (
                (fill, edge), (hover, edge), (pressed, edge),
                (disabled, disabled_edge), (fill, FOCUS),
            )]
            self._theme_images.extend(images)
            element = 'Workbench.' + name.replace('.', '_')
            style.element_create(element, 'image', images[0],
                                 ('disabled', images[3]), ('pressed', images[2]),
                                 ('focus', images[4]), ('active', images[1]),
                                 border=CONTROL_SLICE, padding=0, sticky='nsew')
            style.layout(name, [(element, {'sticky': 'nsew', 'children': [
                ('Button.padding', {'sticky': 'nsew', 'children': [
                    ('Button.label', {'sticky': 'nsew'})]})]})])
            style.configure(name, padding=(16, 8), foreground=fg, background=SURFACE,
                            font=(self.ui_family, 10), anchor='center')
            style.map(name, foreground=[('disabled', disabled_fg)],
                      background=[('disabled', SURFACE), ('active', SURFACE), ('pressed', SURFACE)])
        fields = [rounded_image(self.root, fill, edge) for fill, edge in (
            (INPUT_BG, LINE), (INPUT_BG, FOCUS), (SOFT, LINE),
        )]
        self._theme_images.extend(fields)
        style.element_create('Workbench.field', 'image', fields[0],
                             ('disabled', fields[2]), ('focus', fields[1]),
                             border=CONTROL_SLICE, padding=0, sticky='nsew')
        style.layout('TEntry', [('Workbench.field', {'sticky': 'nsew', 'children': [
            ('Entry.padding', {'sticky': 'nsew', 'children': [
                ('Entry.textarea', {'sticky': 'nsew'})]})]})])
        for name in ('TEntry', 'TCombobox', 'TSpinbox'):
            style.configure(name, fieldbackground=INPUT_BG, background=INPUT_BG,
                            foreground=TEXT, insertcolor=TEXT, arrowcolor=MUTED,
                            bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                            padding=(8, 4), arrowsize=12)
            style.map(name, fieldbackground=[('disabled', SOFT), ('readonly', INPUT_BG)],
                      foreground=[('disabled', MUTED)], bordercolor=[('focus', FOCUS)],
                      lightcolor=[('focus', FOCUS)], darkcolor=[('focus', FOCUS)],
                      background=[('active', SOFT), ('readonly', INPUT_BG)],
                      selectbackground=[('!disabled', SELECTION_BG)],
                      selectforeground=[('!disabled', SELECTION_FG)])
        style.configure('TEntry', padding=(12, 8), background=SURFACE)
        style.map('TEntry', background=[('disabled', SURFACE), ('readonly', SURFACE),
                                       ('focus', SURFACE), ('active', SURFACE)])
        self.root.option_add('*TCombobox*Listbox.background', INPUT_BG)
        self.root.option_add('*TCombobox*Listbox.foreground', TEXT)
        self.root.option_add('*TCombobox*Listbox.selectBackground', SELECTION_BG)
        self.root.option_add('*TCombobox*Listbox.selectForeground', SELECTION_FG)
        self.root.option_add('*TCombobox*Listbox.font', (self.ui_family, 10))

        style.configure('Treeview', background=INPUT_BG, foreground=TEXT, fieldbackground=INPUT_BG,
                        rowheight=32, font=(self.ui_family, 10), borderwidth=0,
                        bordercolor=INPUT_BG, lightcolor=INPUT_BG, darkcolor=INPUT_BG)
        style.configure('Treeview.Heading', background=SOFT, foreground=MUTED, relief='flat',
                        font=(self.ui_family, 10), padding=(12, 8), borderwidth=0)
        style.map('Treeview', background=[('selected', SELECTION_BG)],
                  foreground=[('selected', SELECTION_FG)])
        style.map('Treeview.Heading', background=[('active', HOVER)])
        style.configure('TProgressbar', background=PRIMARY, troughcolor=INPUT_BG,
                        bordercolor=SURFACE, lightcolor=PRIMARY, darkcolor=PRIMARY,
                        borderwidth=0, thickness=4)
        style.configure('TScrollbar', background=SCROLL, troughcolor=SURFACE,
                        bordercolor=SURFACE, lightcolor=SCROLL, darkcolor=SCROLL,
                        arrowcolor=MUTED, borderwidth=0, width=8, arrowsize=12)
        style.map('TScrollbar', background=[('active', SCROLL_HOVER)])
        for direction, sticky in (('Vertical', 'ns'), ('Horizontal', 'ew')):
            style.layout(direction + '.TScrollbar', [
                (direction + '.Scrollbar.trough', {'sticky': sticky, 'children': [
                    (direction + '.Scrollbar.thumb', {'expand': '1', 'sticky': 'nsew'})]})])
        self.root.configure(background=BG)

    def heading(self, panel, title, text=None):
        """在页面顶部创建标题和可选说明，并随容器宽度调整说明换行。"""
        head = ttk.Frame(panel)
        head.pack(fill='x', pady=(0, 24))
        ttk.Label(head, text=title, style='H.TLabel').pack(anchor='w')
        if text:
            description = ttk.Label(head, text=text, style='Muted.TLabel', justify='left')
            description.pack(anchor='w', pady=(4, 0), fill='x')
            head.bind('<Configure>', lambda e: description.configure(wraplength=max(100, e.width - 8)))

    def rule(self, panel, pady=(12, 12), side='top'):
        """在指定位置绘制分隔线。"""
        tk.Frame(panel, bg=LINE, height=1).pack(side=side, fill='x', pady=pady)

    def action(self, panel, text, callback):
        """创建主操作按钮，将其加入任务运行时统一启停的按钮列表并返回按钮。"""
        button = ttk.Button(panel, text=text, command=callback, style='Primary.TButton')
        button.pack(anchor='w', pady=(16, 0))
        self.buttons.append(button)
        return button

    def field(self, parent, label, variable, width=14):
        """创建带标签的输入栏，并返回其容器框架。"""
        row = ttk.Frame(parent)
        row.pack(side='left', fill='x', expand=True, padx=(0, 12))
        ttk.Label(row, text=label, style='Muted.TLabel').pack(anchor='w', pady=(0, 8))
        ttk.Entry(row, textvariable=variable, width=width).pack(fill='x')
        return row
