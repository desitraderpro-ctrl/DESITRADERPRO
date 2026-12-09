"""Fresh browser-test backend. No saved user accounts or credentials are loaded."""
import argparse
import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from desitraderpro.app import create_app

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--live-exchange', action='store_true')
    args = parser.parse_args()
    # Live mode uses public exchange data with an empty account database.
    app = create_app(args.data_dir, start_workers=args.live_exchange)
    uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False)
