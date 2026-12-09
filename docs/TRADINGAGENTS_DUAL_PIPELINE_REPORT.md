# DesiTraderPro EA — TradingAgents dual-pipeline implementation report

Prepared 17 November 2026.

The existing DesiTraderPro EA now contains two isolated Institutional AI analysis pipelines, the pinned original TauricResearch TradingAgents workflow, specialized deterministic order-flow controllers, source-bound browser observation analysis, and the existing Signals dashboard integration. The desktop remains the existing PySide6/QWebEngine application with its local FastAPI service and React interface.

Software implementation and displayed market observations have separate acceptance boundaries. Genuine HeatCharting and Tradfye screens were inspected in the existing authenticated sessions. That establishes what the websites displayed during inspection. It does not establish an authorized complete numerical event feed, capture of every exchange tick, actionable signal accuracy, or profitable performance.

Final test, package, and actual model-run outcomes are recorded by the parent finalizer in [FINAL-VERIFICATION.json](%USERPROFILE%/Documents/Codex/2026-11-17/trace-id-fc4614aeddab3a28d99849e3813a154d/outputs/tradingagents-dual-signals/FINAL-VERIFICATION.json). Before the latest model-output containment fix, the Python application regression suite completed with **728 passed, 1 skipped and 1 warning in 356.24 seconds**, exit code 0. Six additional packaged-diagnostic tests passed. Post-containment test results, package verification and actual model acceptance must be read from the final verification record; the recorded model attempt did not complete all twelve original roles.

## Strict instrument and source isolation

| Pipeline | Assigned source | Primary timeframe | Excluded substitutions |
| --- | --- | --- | --- |
| BTCUSDT | Existing Tradfye integration only | M1 | HeatCharting, MT5, Yahoo Finance, TradingView and other providers |
| XAUUSD gold spot | Existing HeatCharting integration only | M1 | Tradfye, GC futures, tokenized XAUT and other providers |

The reusable analytical modules are shared software. Their market state is separate: numerical engines, visual engines, footprints, rolling delta, session CVD, profile state, order-book state, SQLite histories, strategy configuration generations, candidate identities and review contexts belong to their assigned instrument. Incoming events and review evidence must match both the instrument and its assigned source.

The system does not join the two markets to create artificial source agreement. Futures quantities and futures DOM cannot become executable XAUUSD liquidity. Unsupported instruments, wrong-source events, stale evidence and missing required fields retain explicit rejection or unavailable states.

## Original TradingAgents integration

The internal checkout is [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents), official tag **v0.7.1**, version **0.7.1**, commit **c4544913a14ed3df5f1ed7b9e8483270ce20682a**. Attribution and the [Apache-2.0 license](%USERPROFILE%/Documents/Codex/2026-11-13/fix-this-all-issues-and-connect-2/outputs/DESITRADERPRO-EA/vendor/TradingAgents/LICENSE) are retained. Installation and source hashes are recorded in [tradingagents-runtime.json](%USERPROFILE%/Documents/Codex/2026-11-13/fix-this-all-issues-and-connect-2/outputs/DESITRADERPRO-EA/vendor/tradingagents-runtime.json). The compatible model/graph dependencies run in a dedicated Python environment at `D:/Codex/runtimes/desitraderpro-tradingagents/.venv/Scripts/python.exe`.

The application calls the original agent factories and preserves upstream GraphSetup/LangGraph analyst, debate, research-manager, trader and risk orchestration. Application adapters inject source-only tools and telemetry into a private invocation context. The standalone CLI and the high-level propagation path that performs independent instrument lookup or daily settlement are not used as the live signal entry point.

All twelve original roles are integrated for each instrument:

| Original role | Application responsibility |
| --- | --- |
| Market Analyst | Technical interpretation of the supplied M1 context and genuinely available supporting indicators |
| Sentiment Analyst | Interpret authorized source sentiment, or report its absence |
| News Analyst | Interpret authorized source news, or report its absence |
| Fundamentals Analyst | Relevant supplied macro/fundamental context; unavailable equity statements remain inapplicable |
| Bull Researcher | Independent bullish thesis, conflicts and invalidation |
| Bear Researcher | Independent bearish thesis, conflicts and invalidation |
| Research Manager | Original research-debate decision |
| Trader | Structured analytical proposal with grounded references |
| Aggressive Analyst | Original aggressive risk argument |
| Conservative Analyst | Original conservative risk argument |
| Neutral Analyst | Original balanced risk argument |
| Portfolio Manager | Original final analytical review of the signal proposal |

Agent tools read an immutable snapshot of the assigned existing integration. They do not use a second website or an external market-data fallback. Missing news, fundamentals, social sentiment, indicators, trade executions or DOM are unavailable. Source adapters provide no replacements, and model prose is not accepted source evidence. Mandatory deterministic data-quality checks remain authoritative.

The compiled original workflow supports bounded visual-context reviews as well as qualifying numerical-candidate reviews. Visual-context reviews explicitly retain unconfirmed observations and Hold/No Trade treatment when verified executions or entry/stop/target references are absent. Actual execution of every original role is an acceptance result, documented in the final verification record; package installation alone is insufficient proof.

## Specialized order-flow processing

Each numerical pipeline contains eleven deterministic roles: Data Capture; Footprint; Delta & CVD; Absorption; DOM Intelligence; Volume Profile; Market Structure; Data Validation; Signal Filtering; Final Decision; and Exhaustion & Momentum.

They evaluate approved normalized events once through the existing background queue. The calculations support diagonal and stacked imbalance, bar and rolling delta, session CVD, divergence, activity baselines, absorption scoring with structural response, execution-matched DOM replenishment, volume-profile levels, sweeps, displacement and momentum. Missing inputs do not become neutral confirmation, and correlated evidence shares configured groups rather than being counted repeatedly.

Tier A reversals, Tier B continuations and Tier C opportunistic candidates have separate mandatory evidence gates. Scores represent configured evidence strength, not calibrated probabilities of profit. A rule-qualified candidate remains preliminary until its required original TradingAgents review approves it and the final controller rechecks source freshness, candidate identity/version, configuration generation, lifecycle and structural references. A late review cannot revive an expired or invalidated candidate.

Each source-bound visual pipeline separately monitors browser observations, market structure, liquidity, order flow, momentum, volatility, traps, supporting timeframes, risk and consensus. Displayed DOM/accessibility information and screenshot/OCR observations retain their methods, timestamps and quality flags. Visual interpretation cannot turn displayed numbers into verified exchange executions or reconstruct unseen events.

The packaged startup diagnostics report the actual registered role counts:

| Role family | Per instrument | Aggregate across the two instruments |
| --- | --- | --- |
| Deterministic numerical roles | 11 | 22 |
| Source-bound visual roles | 10 | 20 |
| Original TradingAgents roles | 12 | 24 instrument-role assignments |

These are configured/registered roles. They are separate from the count of original agents that successfully completed a real model review.

## Genuine vendor observations and their limits

Inspection reused the existing authenticated embedded browsers. No synthetic market event was injected to produce the live observation records, and broker workers were excluded from the acceptance host.

| Existing website | Display verified during interface inspection | Interpretation boundary |
| --- | --- | --- |
| HeatCharting | Three gold panes: M30 TPO, M1 footprint and M1 heatmap; visible footprint cells and a displayed Vol 20 label | The M30 TPO is supporting context. M1 remains the signal timeframe. Visible cell values and a volume label do not prove a complete aggressor-side event sequence or complete price-level history. |
| Tradfye | BTCUSDT M1 footprint, headline delta labeled in BTC, CVD labeled as dollar notional, POC and displayed DOM; a LIVE indication after resynchronization | BTC delta and dollar-notional CVD preserve different units and are not summed or treated as interchangeable. Displayed depth does not prove execution, cancellation or replenishment events. |
| Tradfye vendor decision | WAIT with a bearish leaning was visible | A vendor leaning is an observed opinion, not a confirmed SELL and not authority to bypass the application's gates. |

The recorded quote and chart values are historical observations from the inspection interval. They are not current prices or current actionable signals. Existing saved-session capture records are available in [LIVE-CHART-DATA-INSPECTION.json](%USERPROFILE%/Documents/Codex/2026-11-17/trace-id-fc4614aeddab3a28d99849e3813a154d/outputs/tradingagents-dual-signals/LIVE-CHART-DATA-INSPECTION.json) and [LIVE-DUAL-PIPELINE-ACCEPTANCE.json](%USERPROFILE%/Documents/Codex/2026-11-17/trace-id-fc4614aeddab3a28d99849e3813a154d/outputs/tradingagents-dual-signals/LIVE-DUAL-PIPELINE-ACCEPTANCE.json).

The integrated observer can process permitted numerical events and available browser-visible updates. Browser rendering, hidden panes, OCR confidence, unchanged evidence, session state and source clocks constrain what is observable. The implementation does not claim that it reads an inaccessible vendor WebSocket, captures every tick, verifies every footprint execution, or obtains a complete genuine DOM feed merely because the website is live. Numerical-source approvals remain separate and truthful; unavailable fields stay unavailable.

## Local Ollama configuration and recovery

The configured local provider is Ollama at `http://127.0.0.1:11434/v1`, using **qwen3:1.7b** for quick and deep roles. The current default response cap is **128 tokens**, the review timeout is **600 seconds**, and optional thinking is disabled through the supported local-server setting together with the concise no-thinking context. These are bounded local CPU settings, not latency guarantees.

The installed official server is `D:/Codex/runtimes/ollama/v0.40.16-cpu/ollama.exe`; existing models are under `D:/Codex/runtimes/ollama/models`. Enabled reviews at the exact default loopback address can recover the local server automatically. The launcher checks health before starting, launches a hidden process, shares startup between instruments, uses a cooldown and bounded readiness wait, and does not download models or terminate an existing user server. Periodic local health checks expose disconnection and recovery.

Model inference runs outside the GUI and high-frequency event path. A missing provider or failed model review leaves the rule engine operational and the candidate explicitly preliminary. The existing Institutional settings expose provider, quick/deep models, endpoint, token/timeout limits and provider checks. Optional API credentials use per-instrument Windows DPAPI-backed storage and are excluded from returned configuration snapshots.

The recorded Ollama original-workflow attempt **timed out after 946,482.869 ms**. Seven original roles completed: the four analysts, Bull Researcher, Bear Researcher and Research Manager. Trader started; complete twelve-role acceptance was false. This observed duration does not establish practical aggressive-scalping latency or successful end-to-end model acceptance. [OLLAMA-ACCEPTANCE.json](%USERPROFILE%/Documents/Codex/2026-11-17/trace-id-fc4614aeddab3a28d99849e3813a154d/outputs/tradingagents-dual-signals/OLLAMA-ACCEPTANCE.json) retains the attempt, while the final verification record determines the post-fix acceptance outcome.

That real attempt also produced unsupported claims about a 200-period SMA, news and social activity that were absent from the supplied source observations. They are model hallucinations, not market facts. The containment layer preserves raw model prose explicitly as **UNVERIFIED audit output**, while immutable-source summaries replace graph downstream context and primary displayed evidence. Typed model opinions remain labeled opinions: they cannot create missing facts, invent or change entry/stop/target references, or override deterministic eligibility and data-quality gates. Validation and packaging of this latest containment change are recorded separately in the final verification JSON.

## Existing Signals dashboard, persistence and execution boundary

Institutional AI → Signals contains separate BTCUSDT/Tradfye and XAUUSD/HeatCharting sections, shared instrument/source/direction/tier/status filters, independent settings and stored histories, clickable signal breakdowns, agent reports and approval/rejection reasons, source timestamps, lifecycle records, provider health and measured processing durations. Composite instrument/candidate identities prevent one market's notifications or expanded report from selecting the other market's candidate.

The signal path receives data, calculates evidence, reviews proposals and publishes dashboard records. It has no broker-order interface and does not enable upstream simulated execution. Existing broker configuration, positions and trading permissions are outside this integration. Entry, stop and targets are analytical references.

Final confirmed, developing, rejected, invalidated and expired records remain distinguishable. Audit persistence retains event/candidate identities and rejection reasons. Performance fields describe defined recorded/replay outcome assumptions and remain unavailable where no valid sample exists. Out-of-sample calibration, realistic costs and representative genuine vendor recordings are required before any claim about signal accuracy or trading expectancy.

## Fourteen repository references and final acceptance

The earlier fourteen-repository reference review remains documented in [REQUESTED-14-REPOSITORIES.md](%USERPROFILE%/Documents/Codex/2026-11-13/fix-this-all-issues-and-connect-2/outputs/DESITRADERPRO-EA/docs/REQUESTED-14-REPOSITORIES.md) and its JSON companion. Those references cover TradingAgents, gstack, agency-agents, Paperclip, OpenBB, browser-use, AgentMemory, scientific-agent-skills, diagram-design, cybersecurity skills, harness-engineering references, OpenViking, UI/UX Pro Max and design resources.

This continuation installs TradingAgents as an actual internal runtime dependency. The other references inform architecture, review, UI, measurement and verification; they are not represented as fourteen running services or market feeds. Earlier inventory descriptions of unrelated existing broker/price modules do not change the strict sources of these two new pipelines.

The completed pre-containment regression suite validates application behavior and the tested software contracts at that revision. It does not establish live feed completeness, out-of-sample signal accuracy, or model-provider acceptance. The final acceptance record separately records post-fix deterministic unit/replay validation, authenticated dashboard and lifecycle checks, application regression results, packaged executable checks, actual original-agent/model execution, and genuine vendor observations. Complete real model acceptance remains incomplete unless that record proves otherwise. Software fixtures are confined to tests. Historical live observations and model reports are never promoted to current actionable signals to satisfy an acceptance count.



## Final measured delivery verification

The final application regression suite, after report containment and diagnostic fixes, passed **734 tests, with 1 skipped and 1 warning, in 296.37 seconds** (exit code 0). The focused runtime/containment/diagnostic suite passed 49 tests with 1 skipped; the original graph environment passed 28 runner regressions. These overlapping suites are reported separately. Ruff and mypy passed; mypy checked 71 application source files. The existing targeted Institutional browser checks passed.

The final executable built successfully and passed its isolated frozen self-check, including authenticated HTTP snapshots, both independent pipeline schemas, institutional WebSocket delivery, runtime imports and history serialization. Package integrity verified 67 frozen Python modules, the final raw review adapters, 13 frontend files, 84 pinned upstream source files and the upstream manifest/license. The source archive passed its CRC check. The existing desktop shortcut now targets the verified delivery launcher. The currently running older EA was not restarted or interrupted.

The final bounded Ollama acceptance used the **packaged worker sources** and the same genuine recorded browser observation. It completed **7 of 12 original roles**, measured **600,447.231 ms** overall, and timed out. Complete original-workflow acceptance **did not pass**. See `OLLAMA-CONTAINED-ACCEPTANCE.json` for exact statuses and cleanup. The earlier unsupported raw model claims remain preserved separately as unverified audit evidence of the defect; they cannot supply missing facts to the graph or confirmed signals.

This recorded-context acceptance does not establish a current actionable market signal. No confirmed live BUY/SELL was generated by this delivery. Fresh updated-workspace acceptance, any authorized complete numerical source interface, and out-of-sample calibration remain separate requirements. `FINAL-VERIFICATION.json` records these limits explicitly.
