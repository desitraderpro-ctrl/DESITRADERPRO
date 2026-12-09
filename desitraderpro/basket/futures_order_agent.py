"""Deterministic Binance basket allocation within the operator's enabled order types."""


def entry_allocations(kinds, count, requested_limits, adaptive):
    """Yield the configured mix first, then progressively reduce immediate demand."""
    if len(kinds) == 1:
        yield kinds * count
        return
    if not 1 <= requested_limits < count:
        return
    last_limit_count = count - 1 if adaptive else requested_limits
    for limit_count in range(requested_limits, last_limit_count + 1):
        yield (
            ("MARKET", "LIMIT_GTD")
            + ("MARKET",) * (count - limit_count - 1)
            + ("LIMIT_GTD",) * (limit_count - 1)
        )
