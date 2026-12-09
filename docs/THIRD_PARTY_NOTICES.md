# Third-party components and reference toolkit

DESITRADERPRO EA uses the owner's supplied logo, retained unchanged as `logo-original.jpg`. Resized assets preserve its proportions. No replacement brand mark has been generated.

## Runtime components

| Component | Role | Upstream licence |
|---|---|---|
| Python | Windows runtime | Python Software Foundation licence |
| FastAPI / Pydantic | Typed local API | MIT |
| Starlette / Uvicorn | HTTP/WebSocket runtime | BSD-3-Clause |
| websockets | Authenticated live UI updates | BSD-3-Clause |
| psutil | Host measurements | BSD-3-Clause |
| MetaTrader5 Python package | Official terminal data/identity API | MIT as declared by the installed wheel; broker terminal itself is separate |
| PySide6 / Shiboken6 / Qt | Windows shell and embedded browser | LGPL-3.0-only or applicable GPL alternatives as declared upstream |
| Qt WebEngine / Chromium | Embedded web rendering | Qt and Chromium third-party licences; retain bundled notices |
| NumPy | MetaTrader5 dependency | BSD and bundled dependency notices |
| React / React DOM | Shared user interface | MIT |
| Lucide React | Interface icons | ISC |
| TradingView Lightweight Charts | Broker-candle visualization | Apache-2.0; TradingView attribution is visible below charts |

Collected upstream licence texts are in `docs/third-party-licenses`. Keep all notices included in the portable runtime. No Qt or PySide6 source modifications were made. The portable distribution uses separate replaceable DLLs in `_internal`. Users retain rights under the applicable LGPL terms, including replacement/debugging of the covered libraries. Corresponding Qt/PySide source is available at https://code.qt.io/cgit/pyside/pyside-setup.git/ and https://code.qt.io/cgit/qt/ . Complete distribution compliance review remains part of release acceptance.

Lightweight Charts: https://www.tradingview.com/lightweight-charts/ . Lucide: https://lucide.dev/ . These fit the chosen React presentation stack; neither supplies broker data.

## Installed GitHub toolkit inspection

- `%USERPROFILE%/Documents/Codex/product-toolkit/repos/TradingAgents`: version 0.7.1 installation manifest; inspected configuration, provider example and `TradingAgentsGraph.propagate(company_name, trade_date, asset_type, portfolio)` signature. Research framework, not an MT5 brokerage connection. Not imported into execution.
- `%USERPROFILE%/Documents/Codex/product-toolkit/repos/OpenBB`: version 5.0.0 manifest; inspected current platform README/provider model. Separate financial-data runtime; no live provider requests performed.
- `%USERPROFILE%/Documents/Codex/product-toolkit/repos/paperclip`: installation manifest and directory verified. Not needed for the first local trading slice.
- `D:/Codex/product-toolkit/repos/agentmemory`, `browser-use`, `OpenViking`, `scientific-agent-skills`, `cybersecurity-skills`, `diagram-design`, `awesome-harness-engineering`: source directories verified. No unverified runtime imports. Harness references inspected for explicit contracts and independent validation patterns.
- UI/UX Pro Max and Design Resources for Developers skills read. Product search matched Financial Dashboard; the initial generic gateway recommendation was rejected as a poor fit. Supplied video governs the visual direction. Local icon/font catalogue searched; system fonts avoid network font dependencies.
- gstack router inspected as a toolkit reference; no gstack review or ship workflow claimed. agency-agents source location was not independently verified in the toolkit directories. Available agent role names are not repository integration evidence.

The product does not install every toolkit as a runtime dependency. Future research adapters require explicit subprocess/API boundaries, provider configuration and provenance. Presence on this development machine is not production integration.
