"""阶段四接口：十字段表 → 合并、尺码定价、WooCommerce 导出。"""
from pathlib import Path


def run(settings, stop, emit):
    """校验输入路径和定价规则，执行所选流程并上报进度与产物。停止时保留已完成的文件。"""
    source = Path(settings.get('price_input') or (Path(settings['project']) / 'CSV'))
    if not source.exists():
        raise ValueError(f'价格处理输入不存在：{source}')
    if stop.is_set():
        return
    make_raw = bool(settings.get('make_raw_prices', False))
    match = bool(settings.get('match_prices', True))
    from . import pricing_config as pricing, pipeline

    rules = pricing.resolve_rules(settings.get('price_spread_percent'),
                                  settings.get('window_lower'),
                                  settings.get('window_upper'))
    print(f'尺码梯度定价：同款总价差 ≤ {rules.spread_percent}%，'
          f'候选窗口 [{rules.window_lower}, {rules.window_upper}]', flush=True)
    flows = [name for name, on in (('原价表', make_raw), ('价格匹配', match)) if on]
    print(f'本轮流程：合并表 + {" + ".join(flows) if flows else "直接导出"} + WooCommerce', flush=True)
    try:
        result = pipeline.run(
            source,
            on_step=lambda current, total, text: emit('progress', current=current, total=total, text=text),
            stop=stop,
            rules=rules,
            make_raw=make_raw,
            match=match,
        )
    except pipeline.StopRequested:
        emit('log', text='价格处理已在当前步骤边界停止，已完成产物已保留\n')
        return
    paths = result['paths']
    emit('artifact', path=str(paths.merged), text='合并表')
    if make_raw:
        emit('artifact', path=str(paths.raw.parent), text='原价')
    if match:
        emit('artifact', path=str(paths.matched.parent), text='价格匹配')
    for path in result['wp']:
        emit('artifact', path=str(path), text='WooCommerce CSV')
