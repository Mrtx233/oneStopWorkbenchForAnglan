"""配置商品采集所用的浏览器代理和调试端口。"""
from common.browser import create_browser as _create_browser
from app.constants import PROXY_SERVER

PORT_RANGE = (9222, 9322)
START_RETRIES = 3


def create_browser(browser_path=None):
    """启动并返回使用项目代理的无痕浏览器，启动失败时更换随机调试端口重试。"""
    return _create_browser(
        proxy=PROXY_SERVER, port_range=PORT_RANGE, retries=START_RETRIES,
        browser_path=browser_path,
    )
