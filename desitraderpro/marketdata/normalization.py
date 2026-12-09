import math
from datetime import datetime, timezone

from ..microstructure.identity import ObservationIdentities


def utc(stamp):
    return datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat()


def finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('NONFINITE_VALUE')
    return number


class TickNormalizer:
    """No synthetic transaction sequence; identities are bounded receipt fingerprints."""
    def __init__(self, max_age_ms=5000, gap_ms=10000):
        self.max_age_ms, self.gap_ms = max_age_ms, gap_ms
        self.seen = ObservationIdentities()
        self.historical_seen = ObservationIdentities()
        self.previous = {}
        self.sequences = {}

    def normalize(self, source, raw, received_ms, historical=False):
        symbol = str(raw.get('symbol', ''))
        if not symbol or len(symbol) > 80:
            raise ValueError('INVALID_SYMBOL')
        bid, ask = finite(raw['bid']), finite(raw['ask'])
        if bid <= 0 or ask <= 0:
            raise ValueError('INVALID_PRICE')
        if ask <= bid:
            raise ValueError('LOCKED_QUOTE' if ask == bid else 'CROSSED_QUOTE')
        original = raw.get('broker_time_msc', raw.get('timestamp', raw.get('time_msc')))
        if source == 'external:biquote':
            stamp_value = datetime.fromisoformat(str(raw['timestamp']).replace('Z', '+00:00'))
            if stamp_value.tzinfo is None:
                raise ValueError('TIMESTAMP_TIMEZONE_REQUIRED')
            stamp = int(stamp_value.timestamp() * 1000)
        else:
            stamp = int(raw['time_msc'])
            original = int(original)
        if stamp <= 0:
            raise ValueError('INVALID_TIMESTAMP')
        # MT5 has no globally unique quote ID. Use raw observation fields and the
        # provider's same-millisecond ordinal when supplied, not a made-up trade ID.
        # MQL5 serializes decimal fields as strings while Python emits numbers.
        # Canonical values keep handover from counting the same observation twice.
        quantities = [finite(raw.get(name) or 0) for name in ('last', 'volume', 'volume_real')]
        ordinal = raw.get('tick_ordinal')
        if ordinal is not None and (isinstance(ordinal, bool) or int(ordinal) != ordinal or ordinal < 1):
            raise ValueError('INVALID_TICK_ORDINAL')
        flags = int(raw['flags']) if raw.get('flags') is not None else None
        sequence = raw.get('sequence')
        if not historical and sequence is not None:
            if isinstance(sequence, bool) or int(sequence) != sequence or sequence < 0:
                raise ValueError('INVALID_SEQUENCE')
        identity = [source, symbol, original, bid, ask, quantities[0], flags,
                    quantities[1], quantities[2]]
        issues = []
        seen = self.historical_seen if historical else self.seen
        key, duplicate = seen.observe(identity, ordinal)
        if duplicate:
            issues.append('DUPLICATE')
        if not historical and sequence is not None:
            collector = (source, symbol, raw.get('source'), raw.get('session_id'))
            prior_sequence = self.sequences.get(collector)
            if prior_sequence is not None and sequence <= prior_sequence:
                issues.append('SEQUENCE_REGRESSION')
            elif prior_sequence is not None and sequence > prior_sequence + 1 and raw.get('sequence_scope') == 'SYMBOL_TICK':
                issues.append('COLLECTOR_SEQUENCE_GAP')
            self.sequences[collector] = max(sequence, prior_sequence or 0)
        previous = self.previous.get((source, symbol))
        gap = None
        if not historical and previous:
            if stamp < previous['stamp']:
                issues.append('TIMESTAMP_REGRESSION')
            if stamp - previous['stamp'] > self.gap_ms:
                gap = {'start_ms': previous['stamp'], 'end_ms': stamp,
                       'method': 'OBSERVED_SILENCE; missing transaction count is unknown'}
                issues.append('OBSERVATION_GAP')
        age = received_ms - stamp
        if not historical and age > self.max_age_ms:
            issues.append('STALE')
        if not historical and age < -1000:
            issues.append('FUTURE_TIMESTAMP')
        if raw.get('stale') and 'STALE' not in issues:
            issues.append('STALE')
        if not historical and not set(issues) & {'DUPLICATE', 'TIMESTAMP_REGRESSION', 'SEQUENCE_REGRESSION', 'FUTURE_TIMESTAMP'}:
            self.previous[(source, symbol)] = {'stamp': stamp, 'spread': ask - bid}
        unavailable = source == 'external:biquote'
        def optional(name):
            value = raw.get(name)
            return finite(value) if value is not None else None
        tick = {'source': 'BIQUOTE' if unavailable else 'XM_MT5' if raw.get('broker') == 'XM' else 'MT5',
                'source_id': source, 'symbol': symbol, 'timestamp_utc': utc(stamp),
                'source_timestamp': original, 'received_timestamp_utc': utc(received_ms),
                'time_msc': stamp, 'received_ms': received_ms, 'bid': bid, 'ask': ask,
                'last': None if unavailable else optional('last'),
                'tick_volume': None if unavailable else optional('volume'),
                'real_volume': None if unavailable else optional('volume_real'),
                'spread': ask - bid, 'flags': flags, 'sequence_id': sequence, 'tick_ordinal': ordinal,
                'sequence_basis': 'PROVIDER_OR_COLLECTOR; not an exchange transaction ID',
                'data_quality': 'HISTORICAL' if historical else issues[0] if issues else 'VALID',
                'issues': issues, 'event_key': key, 'gap': gap, 'historical': historical,
                'latency_ms': age, 'spread_change': ask-bid-previous['spread'] if previous else None,
                'market_state': raw.get('marketState', 'UNKNOWN'),
                'transport_source': raw.get('source', 'BIQUOTE' if unavailable else 'MT5'),
                'collector_received_ms': raw.get('received_at_ms'),
                'terminal_received_at_ms': raw.get('terminal_received_at_ms'),
                'session_id': raw.get('session_id'),
                'market_session_open': raw.get('market_session_open'),
                'market_session_evidence': raw.get('market_session_evidence'),
                'market_session_checked_at_ms': raw.get('market_session_checked_at_ms'),
                'volume_classification': 'UNAVAILABLE' if unavailable else 'BROKER_REPORTED; zero is not executed volume',
                'timestamp_basis': raw.get('timestamp_basis', 'BROKER_NORMALIZED_UTC' if not unavailable else 'PROVIDER_ISO8601_UTC')}
        return tick
