import os
import random
from pathlib import Path

from app.constants import PROXY_SERVER

try:
    from DrissionPage import Chromium, ChromiumOptions
    from DrissionPage.errors import ContextLostError
except ImportError:  # DrissionPage 为可选依赖：缺失时降级，保证上层 except 仍成立
    Chromium = None
    ChromiumOptions = None

    class ContextLostError(Exception):
        pass


_BROWSER_PATH_CANDIDATES = (
    os.environ.get('CHROME_PATH'),
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    os.path.expandvars(r'%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe'),
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
)


def find_browser_path(explicit_path=None):
    """按指定路径、CHROME_PATH 和常见安装路径依次查找浏览器，返回首个可用文件路径或 None。"""
    if explicit_path and Path(explicit_path).is_file():
        return str(explicit_path)
    for candidate in _BROWSER_PATH_CANDIDATES:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def create_browser(
    proxy=PROXY_SERVER,
    port_range=(9222, 9322),
    disable_images=False,
    incognito=True,
    retries=3,
    browser_path=None,
):
    """按代理、无痕和图片加载选项启动 Chromium，返回浏览器实例。

    启动失败时重新随机选择调试端口。找不到可执行文件或耗尽尝试次数时抛出 RuntimeError。
    """
    co = ChromiumOptions()
    resolved_path = find_browser_path(browser_path)
    if not resolved_path:
        raise RuntimeError(
            "无法找到浏览器可执行文件路径，请手动配置。"
            "可设置环境变量 CHROME_PATH 或在 user_settings.json 中填写 browser_path。"
        )
    co.set_browser_path(resolved_path)
    if incognito:
        co.incognito(on_off=True)
    if disable_images:
        co.set_argument("--blink-settings=imagesEnabled=false")
    if proxy:
        co.set_argument(f"--proxy-server={proxy}")
    low, high = port_range
    random_port = random.randint(low, high)
    co.set_local_port(random_port)
    for attempt in range(retries):
        try:
            chrome = Chromium(co)
            print(f"浏览器启动成功，端口: {random_port}")
            return chrome
        except Exception as e:
            print(f"端口 {random_port} 启动失败 (尝试 {attempt + 1}/{retries}): {e}")
            random_port = random.randint(low, high)
            co.set_local_port(random_port)
    raise RuntimeError("无法启动浏览器，已重试多次")
