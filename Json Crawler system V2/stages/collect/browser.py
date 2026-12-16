"""封装阶段 01 的浏览器启动、页面脚本重试及页面内容读取。"""
import json
import time

from . import config, logger
from common.browser import create_browser as _create_browser
from common.browser import ContextLostError


def create_browser(
    proxy=config.PROXY_SERVER,
    port_range=config.PORT_RANGE,
    disable_images=config.DISABLE_IMAGES,
    incognito=config.USE_INCOGNITO,
    retries=config.BROWSER_START_RETRIES,
    browser_path=None,
):
    """创建阶段 01 使用的 Chromium 浏览器，将启动参数和默认值转交公共浏览器工厂。返回浏览器实例；启动失败由工厂抛出异常。"""
    return _create_browser(
        proxy=proxy,
        port_range=port_range,
        disable_images=disable_images,
        incognito=incognito,
        retries=retries,
        browser_path=browser_path,
    )


def run_js_with_retry(tab, script, default=None, retries=config.JS_DEFAULT_RETRIES, stop_event=None):
    """执行页面脚本，按异常类型选择重试间隔。停止、重试耗尽或结果为 None 时返回默认值。"""
    for attempt in range(retries + 1):
        if stop_event is not None and stop_event.is_set():
            return default
        try:
            result = tab.run_js(script)
            return default if result is None else result
        except ContextLostError:
            if attempt >= retries:
                return default
            delay = config.JS_CONTEXT_LOST_DELAY
        except Exception as e:
            if attempt >= retries:
                logger.log(f"  JavaScript 执行失败: {e}")
                return default
            delay = config.JS_OTHER_ERROR_DELAY
        if stop_event is not None:
            if stop_event.wait(delay):
                return default
        else:
            time.sleep(delay)


def get_outer_html(tab, stop_event=None) -> str:
    """读取当前页面的完整 outerHTML，失败或停止时返回空字符串。"""
    return run_js_with_retry(
        tab, "return document.documentElement.outerHTML;", default="", stop_event=stop_event,
    )


def evaluate_xpath(tab, xpath, stop_event=None):
    """在浏览器中执行用户 XPath，并提取节点属性、链接或文本。返回候选值列表；XPath 求值错误以带错误标记的字典返回。"""
    return run_js_with_retry(
        tab,
        f"""
        return (() => {{
            const xpath = {json.dumps(xpath)};
            const results = [];
            try {{
                const snapshot = document.evaluate(
                    xpath, document, null,
                    XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null
                );
                for (let i = 0; i < snapshot.snapshotLength; i++) {{
                    const node = snapshot.snapshotItem(i);
                    const val = node.nodeType === 2 ? node.value : (node.href || node.textContent || '');
                    if (val) results.push(val.trim());
                }}
            }} catch(e) {{
                return {{__xpath_error__: String(e)}};
            }}
            return results;
        }})();
        """,
        default=[],
        stop_event=stop_event,
    )
