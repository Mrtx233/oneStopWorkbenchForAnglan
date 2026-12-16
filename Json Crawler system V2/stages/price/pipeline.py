"""按勾选的流程编排合并、价格处理和 WooCommerce 导出。"""
from common.stop import stopped
from . import StopRequested


def run(input_file, on_step=None, stop=None, rules=None,
        make_raw=True, match=True):
    """合并商品表，按开关修正原价或匹配库价，返回各表路径、导出文件和流程开关。

    两项均启用时，匹配以修正表为输入，仍从合并表读取采集价格，并分别导出两张 WooCommerce 表。
    两项均未启用时直接导出合并表。每步开始前检查停止信号，收到请求时抛出 StopRequested。
    """
    from . import merge, fix_prices, export_wp

    names = ['合并十字段表']
    if make_raw:
        names.append('原价修正')
    if match:
        names += ['按尺码匹配价格', '导出未匹配价格']
    names += ['导出 WooCommerce']
    total = len(names)
    state = {'index': 0}

    def checkpoint(name):
        """检查停止信号，收到请求时抛出带步骤名的 StopRequested。"""
        if stopped(stop):
            print(f'已停止，跳过：{name}', flush=True)
            raise StopRequested(name)

    def begin(name):
        """更新步骤序号并通知进度回调，随后检查是否应跳过当前步骤。"""
        state['index'] += 1
        if on_step is not None:
            on_step(state['index'], total, name)
        checkpoint(name)

    begin('合并十字段表')
    data, paths = merge.run(input_file, stop=stop)

    corrected = data
    if make_raw:
        begin('原价修正')
        corrected = fix_prices.run(data, paths.raw, stop=stop)

    if match:
        begin('按尺码匹配价格')
        from . import match_prices, unused_prices
        _, used_prices = match_prices.run(
            corrected, paths.matched, stop=stop, rules=rules, source_data=data,
        )
        begin('导出未匹配价格')
        unused_prices.run(used_prices, paths.unused)

    sources = []
    if make_raw:
        sources.append(paths.raw)
    if match:
        sources.append(paths.matched)
    if not sources:
        sources.append(paths.merged)

    begin('导出 WooCommerce')
    wp = export_wp.run(sources)
    return {
        'paths': paths,
        'wp': wp,
        'make_raw': make_raw,
        'match': match,
    }
