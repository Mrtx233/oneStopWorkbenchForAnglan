"""GUI 无关的串行调度器；后台线程不接触 Tk 控件。"""
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time

from .events import parse_line
from .user_settings import ROOT

FORCE_WAIT_SECONDS = 10
KILL_WAIT_SECONDS = 3


class Controller:
    def __init__(self, python=None):
        """初始化事件队列和停止信号，使用带标准输出的 Python 解释器启动子进程。"""
        self.python = python or sys.executable
        if Path(self.python).name.lower() == 'pythonw.exe':
            self.python = str(Path(self.python).with_name('python.exe'))
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.thread = None
        self.process = None                  # 当前阶段子进程，读写都要持 lock
        self.stop_path = None                # 当前阶段的停止文件路径（跨进程停止的载体）
        self.lock = threading.Lock()         # 保护 process / stop_path：stop 与 _run 会并发访问
        self._force_requested = False
        self._force_thread = None

    @property
    def running(self):
        """判断调度线程是否还在运行，包括阶段之间的切换和任务收尾。"""
        return self.thread is not None and self.thread.is_alive()

    def start(self, stages, settings):
        """复制当前设置，按指定顺序在后台运行各阶段。已有任务时抛出 RuntimeError。"""
        if self.running:
            raise RuntimeError('已有任务正在运行')
        self.stop_event.clear()
        with self.lock:
            self._force_requested = False
            self._force_thread = None
        snapshot = json.loads(json.dumps(settings))
        self.thread = threading.Thread(target=self._run, args=(list(stages), snapshot), daemon=True)
        self.thread.start()

    def stop(self):
        """阻止后续阶段启动，并通过停止文件通知当前子进程保存进度后退出。"""
        self.stop_event.set()
        with self.lock:
            if self.stop_path is not None:
                try:
                    self.stop_path.touch()
                except OSError as exc:
                    self.events.put({'kind': 'log', 'text': f'发送停止请求失败：{exc}\n'})

    def force_stop(self):
        """先请求正常停止，再安排超时终止。若进程仍在创建，稍后由调度线程启动监督。"""
        self.stop()
        with self.lock:
            self._force_requested = True
            self._start_force_locked()

    def _start_force_locked(self):
        """在持有调度锁时为当前子进程启动监督线程，避免重复启动。"""
        if not self._force_requested or self.process is None:
            return
        if self._force_thread is not None and self._force_thread.is_alive():
            return
        self._force_thread = threading.Thread(target=self._force_process, args=(self.process,), daemon=True)
        self._force_thread.start()

    def _force_process(self, process):
        """等待指定进程自行退出，超时后请求终止，仍未退出时再强制结束。"""
        deadline = time.monotonic() + FORCE_WAIT_SECONDS
        while time.monotonic() < deadline:
            if process.poll() is not None:
                return
            time.sleep(0.2)
        self.events.put({'kind': 'log', 'text': '保存等待超时，正在强制结束子进程…\n'})
        try:
            process.terminate()
        except OSError as exc:
            self.events.put({'kind': 'log', 'text': f'结束进程失败：{exc}\n'})
            return
        kill_deadline = time.monotonic() + KILL_WAIT_SECONDS
        while time.monotonic() < kill_deadline:
            if process.poll() is not None:
                return
            time.sleep(0.2)
        try:
            process.kill()
        except OSError as exc:
            self.events.put({'kind': 'log', 'text': f'强制结束失败：{exc}\n'})

    def _run(self, stages, settings):
        """逐个启动阶段进程，转发事件并在收尾时发送一次 finished 事件。

        停止请求优先于阶段结果。其余情况按退出码和结果事件共同判定，只有成功才继续下一阶段。
        """
        outcome = 'success'
        failed_stages = []
        temporary = None
        try:
            temporary = tempfile.TemporaryDirectory(prefix='json-crawler-')
            for stage in stages:
                if self.stop_event.is_set():
                    outcome = 'stopped'
                    break
                self.events.put({'kind': 'stage', 'stage': stage, 'status': 'running'})
                environment = os.environ.copy()
                environment['PYTHONIOENCODING'] = 'utf-8'
                environment['PYTHONUNBUFFERED'] = '1'
                with self.lock:
                    self.stop_path = Path(temporary.name) / f'stop-{stage}'
                popen_kwargs = dict(
                    args=[self.python, '-u', str(ROOT / 'worker.py'), str(stage), str(self.stop_path)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding='utf-8', errors='replace', env=environment,
                    cwd=str(ROOT),
                )
                if os.name == 'nt':
                    popen_kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
                process = subprocess.Popen(**popen_kwargs)
                with self.lock:
                    self.process = process
                    self._start_force_locked()
                process.stdin.write(json.dumps(settings, ensure_ascii=False) + '\n')
                process.stdin.close()
                with self.lock:
                    if self.stop_event.is_set():
                        self.stop_path.touch()
                result = None
                for line in process.stdout:
                    event = parse_line(line, stage)
                    if event['kind'] == 'result':
                        result = event['status']
                    self.events.put(event)
                code = process.wait()
                process.stdout.close()
                with self.lock:
                    self.process = None
                    self.stop_path = None
                status = 'stopped' if self.stop_event.is_set() else (
                    'success' if code == 0 and result == 'success' else
                    'partial' if code == 3 and result == 'partial' else 'failed')
                self.events.put({'kind': 'stage', 'stage': stage, 'status': status})
                if status == 'stopped':
                    outcome = 'stopped'
                    break
                if status != 'success':
                    failed_stages.append(stage)
                    outcome = status
                    break
        except Exception as exc:
            outcome = 'failed'
            self.events.put({'kind': 'log', 'text': f'任务启动或通信失败：{exc}\n'})
        finally:
            with self.lock:
                self.stop_path = None
                self.process = None
            try:
                if temporary is not None:
                    temporary.cleanup()
            except Exception as exc:
                self.events.put({'kind': 'log', 'text': f'停止文件清理失败：{exc}\n'})
            finally:
                self.events.put({'kind': 'finished', 'status': outcome, 'failed_stages': failed_stages})
