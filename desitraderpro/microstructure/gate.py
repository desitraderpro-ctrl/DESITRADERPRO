"""Optional additional entry veto. Never grants execution authorization."""
import hashlib
import json
import time
from pathlib import Path

from ..execution_store import ExecutionBlocked


def config_hash(config):
    body = config.model_dump() if hasattr(config, 'model_dump') else config
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def gate_path(directory, account, symbol):
    key = hashlib.sha256(json.dumps([account, symbol]).encode()).hexdigest()
    return Path(directory) / (key + '.json')


def write_gate(directory, account, symbol, config, decision, now_ms, quote_ms):
    target = gate_path(directory, account, symbol)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps({
        'account_id': account, 'symbol': symbol, 'config_hash': config_hash(config),
        'decision': decision['decision'], 'created_ms': now_ms,
        'expires_ms': min(now_ms + 750, quote_ms + config.max_age_ms),
    }), encoding='utf-8')
    temporary.replace(target)


def require_confirmation(db, account, symbol, side=None):
    policy = db.setting('micro_veto:' + account + ':' + symbol, {})
    if not policy.get('enabled'):
        return
    path = gate_path(Path(db.path).parent / 'analytics' / 'gates', account, symbol)
    try:
        evidence = json.loads(path.read_text(encoding='utf-8'))
        now = time.time() * 1000
        valid = (evidence['account_id'] == account and evidence['symbol'] == symbol
                 and evidence['config_hash'] == policy['config_hash']
                 and evidence['created_ms'] <= now <= evidence['expires_ms'])
        allowed = [side + ' CONFIRMATION'] if side else ['BUY CONFIRMATION', 'SELL CONFIRMATION']
        if not valid or evidence['decision'] not in allowed:
            raise ExecutionBlocked('MICRO_FILTER_' + (evidence['decision'].replace(' ', '_') if valid else 'STALE'))
    except ExecutionBlocked:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        raise ExecutionBlocked('MICRO_FILTER_DATA_UNAVAILABLE') from None
