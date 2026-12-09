# Third-party projects used in this integration

The existing application retains its frameworks. The new feature adds pandas and Arrow history export, uses the public Binance protocol, and implements its own source-isolated market processing. Repository reference commits document the audited source; installed library versions are recorded in the release report. No unrelated trading application was imported.

| GitHub project | License / reference use | Integration role |
|---|---|---|
| [binance/binance-spot-api-docs](https://github.com/binance/binance-spot-api-docs) | No repository license detected; protocol reference only, no repository code copied | Official public trade, aggressor and depth synchronization protocol |
| [fastapi/fastapi](https://github.com/fastapi/fastapi) | MIT | Existing authenticated REST and WebSocket application |
| [encode/uvicorn](https://github.com/Kludex/uvicorn) | BSD-3-Clause | Existing ASGI server |
| [python-websockets/websockets](https://github.com/python-websockets/websockets) | BSD-3-Clause | Public Binance asyncio client and local WebSocket transport |
| [pydantic/pydantic](https://github.com/pydantic/pydantic) | MIT | Strict typed configuration and validation |
| [numpy/numpy](https://github.com/numpy/numpy) | BSD-3-Clause | Existing numeric runtime and calculation verification |
| [pandas-dev/pandas](https://github.com/pandas-dev/pandas) | BSD-3-Clause | Source-scoped historical exports and integrity checks |
| [apache/arrow](https://github.com/apache/arrow) | Apache-2.0 | Parquet history exports without artificial records |
| [tradingview/lightweight-charts](https://github.com/tradingview/lightweight-charts) | Apache-2.0 | Interactive price, CVD and imbalance charts |
| [facebook/react](https://github.com/react/react) | MIT | Existing dashboard and eight chart component lifecycle |
| [vitejs/vite](https://github.com/vitejs/vite) | MIT | Existing frontend production build |
| [microsoft/TypeScript](https://github.com/microsoft/TypeScript) | Apache-2.0 | Existing chart data contracts and static checks |
| [lucide-icons/lucide](https://github.com/lucide-icons/lucide) | ISC; icon-origin notices retained | Existing accessible dashboard icons |
| [microsoft/playwright](https://github.com/microsoft/playwright) | Apache-2.0 | Chart interaction, source isolation and WebSocket browser tests |

TradingView Lightweight Charts is Apache-2.0. Its TradingView attribution logo and a visible TradingView link are retained in the chart workspace. Python and npm distributions retain their bundled license files. Lucide includes notices for its upstream icon origins; use the complete LICENSE text rather than treating every icon as one license.

Binance Spot API documentation was used as a linked protocol reference. No source code from that repository was copied or vendored.
