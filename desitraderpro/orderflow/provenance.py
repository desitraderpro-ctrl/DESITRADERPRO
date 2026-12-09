import math
from datetime import datetime, timezone
from decimal import Decimal


def positive(value):
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError('Positive finite market value required')
    return result


def aligned(price, step):
    return Decimal(str(price)) % Decimal(str(step)) == 0


def envelope(source_id, broker, instrument, kind, quality, original_ms, received_ms, sequence, normalized_ms=None, **extra):
    stamp = int(normalized_ms) if normalized_ms is not None else int(original_ms) if original_ms is not None else int(received_ms)
    if stamp <= 0 or stamp > received_ms + 5000:
        raise ValueError('Invalid market timestamp')
    return {'source_id': source_id, 'broker_or_exchange': broker, 'instrument': instrument,
            'original_timestamp_ms': original_ms,
            'utc_timestamp': datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat(),
            'normalized_timestamp_ms': stamp, 'receive_timestamp_ms': received_ms,
            'timestamp_basis': 'SOURCE_UTC' if original_ms is not None else 'LOCAL_RECEIPT_NO_SOURCE_TIMESTAMP',
            'data_type': kind, 'data_quality': quality, 'validation_status': 'VALIDATED',
            'sequence_id': sequence, **extra}
