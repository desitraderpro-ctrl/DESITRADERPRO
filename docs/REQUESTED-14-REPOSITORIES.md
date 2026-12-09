# Requested 14 GitHub repositories — actual usage

These are the 14 development-toolkit repositories named in your installed-repository list. They are different from the 14 application dependencies recorded by the previous order-flow implementation.

All 14 were reviewed as development references. The table identifies the concrete scope of that use. They have **not** all been embedded as running services in the trading app. In particular, TradingAgents, OpenBB, Paperclip, AgentMemory and OpenViking do not provide its live execution price, and their optional model-backed services are not claimed operational. The app obtains real prices through its existing official MT5 workers and optional BiQuote adapter.

No code from these repositories was copied into the application. Existing application-library notices remain in THIRD_PARTY_ORDERFLOW.md. The JSON companion records the exact local reference files and SHA-256 hashes.

| Repository | Use in this continuation |
|---|---|
| [gstack](https://github.com/garrytan/gstack) | SQL/race-condition, async I/O, complete-control and distribution review. Existing authorization kept; paper decisions use a lock and unique key. |
| [agency-agents](https://github.com/msitarzewski/agency-agents) | Evidence-based acceptance: report actual quote timestamps, real received depth, passing tests and unmet live-Gold acceptance separately. Three coordinated child agents completed native, market-data and risk/QA repairs in the preceding continuation; this continuation integrates their work. These repositories remain development references, not 14 running services. |
| [paperclip](https://github.com/paperclipai/paperclip) | Reference for explicit running/completed/failed/cancelled job states and single-job ownership; historical requests expose their states. |
| [TradingAgents](https://github.com/TauricResearch/TradingAgents) | Reference for validated configuration and bounded research/risk settings. AI research outputs have no market-price or broker-execution authority. |
| [OpenBB](https://github.com/openbq-org/OpenBB) | Reference for provider identity, capabilities and source-specific adapters. The actual real-time Gold provider is MT5; OpenBB is not represented as a live tick source. |
| [browser-use](https://github.com/browser-use/browser-use) | Reference for isolated local browser lifecycle and cleanup. Browser acceptance uses the existing Playwright harness on an isolated local test host. |
| [agentmemory](https://github.com/rohitg00/agentmemory) | Reference for persistent scoped state and restart boundaries. Application configuration and source-specific raw observations persist in SQLite; no chat capture or memory daemon enabled. |
| [scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills) | Applied measurement/assumption discipline: quote counts are estimates, signal scores are not probabilities, observed p95 is not a capacity claim. |
| [diagram-design](https://github.com/cathrynlavery/diagram-design) | Applied its document-selection guidance: use a concise architecture table for component responsibilities and boundaries. No new diagram or global style changes. |
| [Anthropic-Cybersecurity-Skills](https://github.com/mukul975/Anthropic-Cybersecurity-Skills) | Authentication, message validation and leakage review reference, applied to local application tests only; no third-party security scan. |
| [awesome-harness-engineering](https://github.com/ai-boost/awesome-harness-engineering) | Applied separate tool authority, explicit failure states, test-vs-live isolation and evidence-bearing evaluation; no LLM produces prices. |
| [OpenViking](https://github.com/volcengine/OpenViking) | Reference for inspectable source-organized storage. Raw and derived records remain separately queryable. Its server/models are not integrated or started. |
| [ui-ux-pro-max-skill](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) | Used the installed React effects search and UI guidance for polling cleanup, controls, feedback, labels, responsive layout and visual inspection. |
| [design-resources-for-developers](https://github.com/bradtraversy/design-resources-for-developers) | Used chart/icon resource guidance while retaining React, TradingView Lightweight Charts and Lucide already used by this dashboard. |
