import argparse
import multiprocessing

import uvicorn

from .app import create_app


def main():
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(description="DESITRADERPRO EA local host")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--companion",
        action="store_true",
        help="Restricted companion listener for a private HTTPS proxy",
    )
    args = parser.parse_args()
    app = create_app(
        scope="companion" if args.companion else "operator", start_workers=not args.companion
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
