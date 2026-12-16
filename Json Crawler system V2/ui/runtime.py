"""工作台任务启停与日志。"""
from datetime import datetime
from pathlib import Path
import queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from app.constants import NAMES, STATUS
from .theme import bind_focus_border, LINE, LOG_BG, LOG_FG, MUTED, SELECTION_BG, SELECTION_FG, SURFACE, TEXT


class CrawlerRuntime:
    def start(self, stages, action='run'):
        """校验任务设置并提交后台任务，随后冻结操作按钮、保存设置快照并更新状态；运行中重复启动会忽略，校验失败会弹窗。"""
        if self.busy:
            return
        try:
            if not stages:
                raise ValueError('请至少勾选一个阶段')
            settings = self.settings()
            if 1 in stages and not settings['categories']:
                raise ValueError('请先在链接采集页填写分类列表')
            if 6 in stages:
                if not settings['image_csv'] or not Path(settings['image_csv']).is_file():
                    raise ValueError('请选择阶段 04 导出的 WP CSV 文件')
                if not settings['image_wp_site'].startswith('https://'):
                    raise ValueError('请填写以 https:// 开头的目标 WordPress 地址')
                if not settings['image_workers'].isdecimal() or not 1 <= int(settings['image_workers']) <= 50:
                    raise ValueError('图片并发数必须是 1 到 50 之间的整数')
                settings['image_workers'] = int(settings['image_workers'])
            settings['action'] = action
            self.controller.start(stages, settings)
        except Exception as exc:
            messagebox.showerror('无法启动', str(exc))
            return
        self.busy = True
        self.active_settings = settings
        self.lock_text.set(self._lock_summary(settings))
        self.persist_settings(settings)
        for button in self.buttons:
            button.state(['disabled'])
        self.stop_button.state(['!disabled'])
        self.progress['value'] = 0
        self.append_log(f'\n[{datetime.now():%H:%M:%S}] 开始任务：{stages}，项目：{settings["project"]}\n')
        self.status.set('启动中')

    def stop(self):
        """向正在运行的控制器发送停止请求，并更新状态栏和停止按钮。"""
        if self.busy:
            self.controller.stop()
            self.status.set('正在停止，等待保存完成…')
            self.stop_button.state(['disabled'])

    def append_log(self, text):
        """将文本追加到有容量上限的日志缓冲区，并在日志窗口打开时同步显示且按需跟随末尾。"""
        self.logs.append(text)
        if self.log_window is not None and self.log_window.winfo_exists():
            follow_tail = self.log_text.yview()[1] >= 1.0
            self.log_text.configure(state='normal')
            self.log_text.insert('end', text)
            if int(self.log_text.index('end-1c').split('.')[0]) > 8000:
                self.log_text.delete('1.0', '2000.0')
            if follow_tail:
                self.log_text.see('end')
            self.log_text.configure(state='disabled')

    def show_logs(self):
        """显示或创建日志窗口，并将会话缓冲区内容回放到文本框。"""
        if self.log_window is not None and self.log_window.winfo_exists():
            self.log_window.deiconify()
            self.log_window.lift()
            return
        window = tk.Toplevel(self.root)
        self.log_window = window
        window.title('运行日志 · Anglan')
        window.geometry('980x620')
        window.minsize(720, 420)
        window.configure(bg=SURFACE)
        window.protocol('WM_DELETE_WINDOW', window.withdraw)
        bar = ttk.Frame(window, padding=(24, 16))
        bar.pack(fill='x')
        ttk.Label(bar, text='运行日志', font=(self.ui_family, 18)).pack(side='left')
        ttk.Label(bar, text='本次会话', foreground=MUTED).pack(side='left', padx=(12, 0))
        ttk.Button(bar, text='保存日志', command=self.save_log).pack(side='right')
        ttk.Button(bar, text='清空', command=self.clear_log).pack(side='right', padx=8)
        frame = tk.Frame(window, bg=LOG_BG, highlightthickness=1, highlightbackground=LINE)
        frame.pack(fill='both', expand=True, padx=24, pady=(0, 24))
        scrollbar = ttk.Scrollbar(frame)
        scrollbar.pack(side='right', fill='y', padx=(0, 4), pady=4)
        self.log_text = tk.Text(
            frame, bg=LOG_BG, fg=LOG_FG, insertbackground=TEXT,
            font=(self.mono_family, 11), wrap='word', relief='flat', bd=0, padx=16, pady=16,
            highlightthickness=0, yscrollcommand=scrollbar.set,
            selectbackground=SELECTION_BG, selectforeground=SELECTION_FG,
        )
        self.log_text.pack(side='left', fill='both', expand=True)
        bind_focus_border(self.log_text, frame)
        scrollbar.configure(command=self.log_text.yview)
        self.log_text.insert('end', ''.join(self.logs))
        self.log_text.see('end')
        self.log_text.configure(state='disabled')

    def clear_log(self):
        """清空日志缓冲区和日志窗口中的可见内容。"""
        self.logs.clear()
        self.log_text.configure(state='normal')
        self.log_text.delete('1.0', 'end')
        self.log_text.configure(state='disabled')

    def save_log(self):
        """将会话日志另存为 UTF-8 日志文件；用户取消时不执行保存，写入失败时显示错误。"""
        path = filedialog.asksaveasfilename(defaultextension='.log', filetypes=[('日志', '*.log')])
        if path:
            try:
                Path(path).write_text(''.join(self.logs), encoding='utf-8')
            except OSError as exc:
                messagebox.showerror('日志保存失败', str(exc))

    def poll(self):
        """在 Tk 主线程分批处理后台事件并更新界面。若已请求关窗且任务结束，则销毁窗口并停止轮询。"""
        for _ in range(250):
            try:
                event = self.controller.events.get_nowait()
            except queue.Empty:
                break
            kind = event['kind']
            if kind == 'log':
                self.append_log(event['text'])
            elif kind == 'stage':
                stage = event['stage']
                self.status.set(f'{stage:02d} {NAMES[stage]} · {STATUS.get(event["status"], event["status"])}')
                self.append_log(f'[{stage:02d}] {NAMES[stage]} · {STATUS.get(event["status"], event["status"])}\n')
            elif kind == 'progress':
                if not self.controller.stop_event.is_set():
                    self.status.set(event.get('text', '运行中'))
                if event.get('total'):
                    self.progress['value'] = 100 * event.get('current', 0) / event['total']
            elif kind == 'artifact':
                self.append_log(f'{event["text"]}：{event["path"]}\n')
            elif kind == 'stats':
                self.stats.set(f'{event["products"]} 个商品')
                self.append_log(f'维度商品数：{event["options"]}；实际值总数：{event["totals"]}\n')
            elif kind == 'preview':
                self.preview.delete(*self.preview.get_children())
                for row in event['rows']:
                    self.preview.insert('', 'end', values=[row.get(c, '') for c in self.preview['columns']])
                self._sync_preview_hint()
                self.stats.set(self.stats.get() + f' · {event["total"]} 个组合 · 显示 {len(event["rows"])} 条')
                if event['missing']:
                    self.append_log(f'缺失勾选维度的商品：{event["missing"]} 个\n')
            elif kind == 'result' and event.get('message'):
                self.append_log(event['message'] + '\n')
            elif kind == 'finished':
                self.busy = False
                self.active_settings = None
                self.lock_text.set('')
                for button in self.buttons:
                    button.state(['!disabled'])
                self.stop_button.state(['disabled'])
                status = event['status']
                label = STATUS.get(status, status)
                self.status.set('任务' + label + (' · 请查看日志' if status in ('failed', 'partial') else ''))
                if status in ('success', 'partial'):
                    self.progress['value'] = 100
                if status == 'failed':
                    self.show_logs()
        if self.closing and not self.controller.running:
            self.root.destroy()
            return
        self.root.after(100, self.poll)

    def close(self):
        """处理窗口关闭请求；任务运行时先征询停止并等待保存，二次确认后才允许强制结束。"""
        if not self.controller.running:
            self.root.destroy()
            return
        if self.closing:
            if messagebox.askyesno('仍要退出', '仍在保存。强制结束可能损坏正在写入的文件，确定退出？'):
                self.status.set('正在强制结束…')
                self.controller.force_stop()
            return
        if messagebox.askyesno('停止并退出', '任务正在运行，是否停止并等待保存后退出？'):
            self.closing = True
            self.stop()
            self.status.set('正在停止并保存…再次关闭可强制退出')
