"""按勾选的流程编排合并、价格处理和 WooCommerce 导出。"""
from common.stop import stopped


class StopRequested(Exception):
    """用户请求停止，已完成步骤的产物保留。"""


def run(input_file, on_step=None, stop=None, rules=None,
        make_raw=True, match=True):
    from . import merge, fix_prices, export_wp

    # 步骤表按勾选拼出来：没勾的流程不进表，既不执行也不占进度条
    names = ['合并十字段表']
    if make_raw:
        names.append('原价修正')
    if match:
        names += ['按尺码匹配价格', '导出未匹配价格']
    names += ['导出 WooCommerce']
    total = len(names)
    state = {'index': 0}

    def checkpoint(name):
        # 步骤边界检查点：已请求停止则抛 StopRequested，交由入口按"停止"处理而非报错
        if stopped(stop):
            print(f'已停止，跳过：{name}', flush=True)
            raise StopRequested(name)

    def begin(name):
        # 进入某一步：先把进度报给工作台，再检查停止
        state['index'] += 1
        if on_step is not None:
            on_step(state['index'], total, name)
        checkpoint(name)

    begin('合并十字段表')
    data, paths = merge.run(input_file, stop=stop)

    # 原价表：修正倒挂（D<C→D=C；内嵌价 p2<p1→p2=p1），修正结果另存一份，合并表本身不动
    corrected = data
    if make_raw:
        begin('原价修正')
        corrected = fix_prices.run(data, paths.raw, stop=stop)

    if match:
        begin('按尺码匹配价格')
        from . import match_prices, unused_prices
        # 匹配产出 used_prices，是下一步「导出未匹配价格」的输入
        _, used_prices = match_prices.run(
            corrected, paths.matched, stop=stop, rules=rules, source_data=data,
        )
        begin('导出未匹配价格')
        unused_prices.run(used_prices, paths.unused)

    # 导出输入：勾了哪个流程就只导哪张表；两个都没勾则直接导合并表
    sources = []
    if make_raw:
        sources.append(paths.raw)
    if match:
        sources.append(paths.matched)
    if not sources:
        sources.append(paths.merged)

    begin('导出 WooCommerce')
    # WP 直接由 style 表（原价表/匹配表）转，产物链 CSV → WP，不再经过 Shopify CSV
    wp = export_wp.run(sources)
    return {
        'paths': paths,
        'wp': wp,
        'make_raw': make_raw,
        'match': match,
    }
