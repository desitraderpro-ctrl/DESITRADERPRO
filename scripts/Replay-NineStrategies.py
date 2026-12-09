"""Replay an identified local XAUUSD M1 CSV without contacting the live EA."""
import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desitraderpro.institutional.strategy_replay import replay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--provenance', required=True)
    parser.add_argument('--spread', type=float, default=.2)
    parser.add_argument('--slippage', type=float, default=.02)
    parser.add_argument('--commission-per-unit', type=float, default=0.)
    args = parser.parse_args()
    bars = []
    with args.input.open(encoding='utf-8-sig', newline='') as source:
        for row in csv.DictReader(source):
            if row.get('instrument', 'XAUUSD') != 'XAUUSD' or row.get('timeframe', 'M1') != 'M1':
                parser.error('Mixed instruments or timeframes are not permitted')
            bars.append({'time': int(row['time']), **{key: float(row[key]) for key in ('open', 'high', 'low', 'close')},
                         'real_volume': float(row.get('real_volume') or 0)})
    result = replay(bars, provenance=args.provenance, spread=args.spread, slippage=args.slippage,
                    commission_per_unit=args.commission_per_unit)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps({key: result[key] for key in ('bar_count', 'strategy_results', 'calibration', 'performance_status')}))


if __name__ == '__main__':
    main()
