import secrets
import time

import pytest

from desitraderpro.bridge import NativeProtocol
from desitraderpro.microstructure.config import AnalyticsConfig
from desitraderpro.microstructure.flow import BookEngine, FootprintEngine, executed_trade


def tick(**changes):
    return {'time_msc': 120001, 'source': 'MT5_MQL5_COPY_TICKS', 'flags': 8 | 16 | 32,
            'last': 101, 'volume_real': 5, 'bid': 100, 'ask': 101, **changes}


@pytest.mark.parametrize('changes', [{'flags': 2 | 4 | 32, 'volume_real': 0, 'last': 0},
                                    {'flags': None}, {'volume_real': 0},
                                    {'source': 'MT5_POLL_SNAPSHOT'}, {'last': 0}])
def test_quotes_are_not_trades_even_when_side_flags_exist(changes):
    assert executed_trade(tick(**changes)) is None


def test_unknown_aggressor_does_not_become_positive_delta():
    trade = executed_trade(tick(flags=8 | 16))
    assert trade['side'] == 'UNKNOWN'
    flow = FootprintEngine(AnalyticsConfig(), .01)
    flow.add(trade)
    snapshot = flow.snapshot(120100)
    assert snapshot['cvd'] is None
    assert snapshot['status'] == 'UNAVAILABLE'
    assert snapshot['unknown_volume'] == 5


def test_quote_rule_only_applies_to_executed_trades_and_is_estimated():
    trade = executed_trade(tick(flags=8 | 16), infer_side=True)
    assert trade['side'] == 'BUY' and trade['quality'] == 'ESTIMATED'
    assert executed_trade(tick(flags=32, volume_real=0), infer_side=True) is None
    assert executed_trade(tick(flags=8 | 32 | 64), infer_side=True)['side'] == 'UNKNOWN'


def test_cvd_and_timeframe_buckets_use_executed_volume():
    flow = FootprintEngine(AnalyticsConfig(ticks_per_level=1), 1)
    flow.add(executed_trade(tick(volume_real=7)))
    flow.add(executed_trade(tick(flags=8 | 16 | 64, volume_real=2)))
    s = flow.snapshot(120100)
    assert s['cvd'] == 5
    assert s['periods']['60']['bars'][0]['delta'] == 5
    assert s['periods']['60']['bars'][0]['time'] == 120
    assert s['periods']['180']['bars'][0]['time'] == 0


def test_stacked_imbalances_require_contiguous_prices():
    flow = FootprintEngine(AnalyticsConfig(ticks_per_level=1), 1)
    for p in [100, 101, 102, 104, 106]:
        flow.add(executed_trade(tick(last=p)))
    stacks = flow.snapshot(120100)['periods']['60']['bars'][0]['stacked_imbalances']
    assert stacks == [{'side': 'BUY', 'levels': [100, 101, 102]}]


def test_book_changes_are_account_session_observations():
    book = BookEngine(AnalyticsConfig())
    def payload(seq, v):
        return {'sequence': seq, 'time_msc': seq * 1000, 'status': 'AVAILABLE',
                'levels': [{'side': 'BID', 'price': 100, 'volume': v}, {'side': 'ASK', 'price': 101, 'volume': 10}]}
    book.add(payload(1, 20), 'one')
    book.add(payload(2, 5), 'one')
    book.add(payload(3, 20), 'one')
    s = book.snapshot(3000)
    assert s['imbalance'] == pytest.approx(1 / 3)
    assert s['observed_replenishments'] == 1
    assert book.snapshot(10000)['status'] == 'STALE'
    book.add(payload(1, 8), 'two')
    assert book.replenishments == 0
    assert not book.add(payload(1, 99), 'two')


def test_versioned_tick_and_book_wire_validate_identity_and_metadata():
    token = secrets.token_hex(32)
    p = NativeProtocol('fixture', 'session', 123, 'QA', token, ['QA'])
    p.receive(f'HELLO|{token}|fixture|session|123|QA'.encode())
    now = int(time.time() * 1000)
    event = p.receive(f'COPYTICK2|{token}|fixture|session|QA|1|{now}|100|101|101|2.5|56|2'.encode())
    assert event['payload']['flags'] == 56
    assert event['payload']['volume_real'] == '2.5'
    assert executed_trade(event['payload'])['side'] == 'BUY'
    book = p.receive(f'BOOK|{token}|fixture|session|QA|1|{now}|AVAILABLE|EVENT|BID,100,2;ASK,101,5'.encode())
    assert book['kind'] == 'book' and len(book['payload']['levels']) == 2
    with pytest.raises(ValueError, match='INVALID_BOOK_LEVEL'):
        p.receive(f'BOOK|{token}|fixture|session|QA|2|{now}|AVAILABLE|EVENT|BID,100,-5'.encode())
    with pytest.raises(ValueError, match='STALE_BOOK'):
        p.receive(f'BOOK|{token}|fixture|session|QA|3|{now-6000}|AVAILABLE|EVENT|BID,100,5'.encode(), now)


@pytest.mark.parametrize('levels', [
    [{'side': 'BID', 'price': 100, 'volume': 1}],
    [{'side': 'BID', 'price': 102, 'volume': 1}, {'side': 'ASK', 'price': 101, 'volume': 2}],
    [{'side': 'BID', 'price': 100, 'volume': float('nan')}, {'side': 'ASK', 'price': 101, 'volume': 2}],
    [{'side': 'BID', 'price': 100, 'volume': -1}, {'side': 'ASK', 'price': 101, 'volume': 2}],
])
def test_invalid_depth_cannot_drive_heatmap_or_imbalance(levels):
    # SIMULATED malformed data only; never sent to a broker or production feed.
    book = BookEngine(AnalyticsConfig())
    assert not book.add({'symbol': 'SIMULATED', 'sequence': 1, 'time_msc': 1000,
                         'status': 'AVAILABLE', 'levels': levels}, 'SIMULATED')
    snapshot = book.snapshot(1000)
    assert snapshot['status'] == 'UNAVAILABLE'
    assert snapshot['imbalance'] is None and snapshot['heatmap'] == []


def test_depth_unavailable_and_stale_have_no_current_imbalance():
    book = BookEngine(AnalyticsConfig())
    payload = {'symbol': 'SIMULATED', 'sequence': 1, 'time_msc': 1000, 'status': 'AVAILABLE',
               'levels': [{'side': 'BID', 'price': 100, 'volume': 3}, {'side': 'ASK', 'price': 101, 'volume': 1}]}
    assert book.add(payload, 'SIMULATED')
    assert book.snapshot(1000)['imbalance'] == .5
    assert book.snapshot(7000)['imbalance'] is None
    assert not book.add({**payload, 'sequence': 2, 'time_msc': 999}, 'SIMULATED')
    assert book.add({**payload, 'sequence': 2, 'time_msc': 1100, 'status': 'UNAVAILABLE', 'levels': []}, 'SIMULATED')
    snapshot = book.snapshot(1100)
    assert snapshot['bids'] == snapshot['asks'] == []
    assert snapshot['imbalance'] is None
    assert len(snapshot['heatmap']) == 1  # Only the real earlier snapshot remains.


def test_native_decimal_strings_reach_real_depth_heatmap():
    # Wire-level SIMULATED native message verifies protocol-to-chart integration.
    token = secrets.token_hex(32)
    protocol = NativeProtocol('fixture', 'session', 123, 'QA', token, ['QA'])
    protocol.receive(f'HELLO|{token}|fixture|session|123|QA'.encode())
    now = int(time.time()*1000)
    event = protocol.receive(f'BOOK|{token}|fixture|session|QA|1|{now}|AVAILABLE|EVENT|BID,100,2;ASK,101,5'.encode())
    book = BookEngine(AnalyticsConfig())
    assert book.add(event['payload'], 'session')
    snapshot = book.snapshot(now)
    assert snapshot['status'] == 'LIVE'
    assert snapshot['heatmap'][0]['levels'][0]['price'] == 100.
    assert snapshot['imbalance'] == pytest.approx(-3/7)
