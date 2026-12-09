def micro_confirmation(factors, config, *, fresh, spread_ok, data_complete=True):
    """Advisory evidence score. Never generates an order or changes authorization."""
    if not fresh or not data_complete:
        return {'decision': 'DATA UNAVAILABLE', 'confidence': 0, 'reasons': ['STALE_OR_INCOMPLETE_FEED'], 'advisory_only': True}
    if not spread_ok:
        return {'decision': 'NO TRADE', 'confidence': 0, 'reasons': ['SPREAD_LIMIT'], 'advisory_only': True}
    usable = {name: item for name, item in factors.items() if item is not None and item.get('value') is not None
              and (item.get('quality') != 'ESTIMATED' or config.allow_estimated_filter)}
    missing = [name for name in config.filter_required if name not in usable]
    if missing:
        return {'decision': 'DATA UNAVAILABLE', 'confidence': 0, 'reasons': [f'MISSING_{name.upper()}' for name in missing], 'advisory_only': True}
    total = sum(config.filter_weights.values())
    buy = sum(weight * max(0, min(1, usable[name]['value'])) for name, weight in config.filter_weights.items() if name in usable)
    sell = sum(weight * max(0, min(1, -usable[name]['value'])) for name, weight in config.filter_weights.items() if name in usable)
    confidence = max(buy, sell) / total if total else 0
    decision = ('BUY CONFIRMATION' if buy > sell else 'SELL CONFIRMATION') if confidence >= config.minimum_confidence else 'WAIT'
    return {'decision': decision, 'confidence': confidence, 'buy_score': buy, 'sell_score': sell,
            'possible_score': total, 'available': list(usable),
            'missing': [name for name in config.filter_weights if name not in usable],
            'factors': factors, 'reasons': [], 'advisory_only': True,
            'method': 'fixed_denominator_missing_evidence_neutral_v1'}
