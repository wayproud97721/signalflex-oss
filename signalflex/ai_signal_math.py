"""Deterministic risk/reward calculations independent of AI rendering."""
from signalflex.ai_extract import number


def risk_reward(item):
    """RR for each take profit as '1:2' strings (None for a target whose ratio cannot be
    computed). Deterministic Decimal math from the post's own prices; an entry zone uses
    its midpoint. Returns [] when direction, entry or SL is missing or SL is on the wrong side."""
    from decimal import localcontext
    with localcontext() as ctx:
        ctx.prec = 96
        return _ratios(item)


def _ratios(item):
    from decimal import Decimal, ROUND_HALF_UP
    direction, stop = item.get('direction'), number(item.get('stop_loss'))
    low, high = number(item.get('entry_zone_low')), number(item.get('entry_zone_high'))
    if (low is None) != (high is None):
        return []
    entry = (low + high) / 2 if low is not None else number(item.get('entry_price'))
    targets = [number(v) for v in item.get('take_profits') or []]
    if direction not in ('BUY', 'SELL') or entry is None or stop is None:
        return []
    sign = 1 if direction == 'BUY' else -1
    risk = (entry - stop) * sign
    if risk <= 0:
        return []
    ratios = []
    for target in targets:
        reward = None if target is None else (target - entry) * sign
        if reward is None or reward <= 0:
            ratios.append(None)
            continue
        value = (reward / risk).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP).normalize()
        ratios.append('1:' + format(value, 'f'))
    return ratios
