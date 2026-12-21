<p align="center">
  <img src="docs/assets/hero-banner.png" alt="Umivo — Minimal Agent Execution Harness & Multi-Tenant Linux Sandbox" width="100%" />
</p>

<p align="center">
  <strong>English</strong> · <a href="README.ru.md">Русский</a>
  &nbsp;&nbsp;|&nbsp;&nbsp;
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-11141b.svg" alt="MIT License" /></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.10%2B-11141b.svg" alt="Python 3.10+" /></a>
  <a href="tests/"><img src="https://img.shields.io/badge/Tests-230%20suites-2563eb.svg" alt="230 test suites" /></a>
</p>

---

### Why Minimal Wins

Heavy scaffolds built for older models—forced planning loops, fixed 30 s timeouts, 20+ narrow wrappers, blind auto-compaction—now throttle frontier models and wreck KV-cache prefixes. **Umivo** strips the loop down to first principles and puts engineering depth into the **OS isolation boundary**, **prompt-cache physics**, and **reproducible verifiers**.

| Layer | Traditional Scaffolds | Umivo |
| :--- | :--- | :--- |
| **System prompt** | 2k–10k+ tokens, model-specific | **237 words**, unified across models ([`prompt.md`](src/umivo/prompt.md)) |
| **Timeouts** | Fixed 30–120 s (polling loops) | **Model-selected** `1 – 86,400 s` per call |
| **Memory** | Blind auto-summarization | **Model-editable `transcript.json`**, auto-compaction off by default |
| **Tools** | 20–40 brittle wrappers | **5 clean tools** (`bash`, `file_edit`, `browser`, `web_search`, `generate_image`) + **MCP Code Mode** |
| **Metering** | Hidden from model | **Inline per-turn meter** (context, input/output/cached tokens, cost, elapsed time) |
| **Sandboxing** | Fat writable containers | **Kernel `ReadonlyRootfs=true`** + `84 KiB` per-user overlay venv + cgroups v2 |

---

## Benchmarks

<p align="center">
  <img src="docs/assets/benchmark-accuracy.png" alt="Umivo 5-Domain Benchmark Accuracy and Speed Comparison" width="100%" />
</p>

<details>
<summary><strong>Full 5-benchmark table (946 tasks · accuracy &amp; net runtime)</strong></summary>

| Benchmark | Tasks | Model | First-Party | DeepSeek Harness | Umivo Minimal Harness | Delta |
| :--- | ---: | :--- | :--- | :--- | :--- | :--- |
| Terminal-Bench 4 | 63 | Claude Opus 5.5 | 54.9% (43.7m) | 57.5% (35.3m) | **61.9%** (39.4m) | **+7.0 pts** |
| Terminal-Bench 4 | 63 | GPT-6-astra | 54.6% (19.0m) | 51.1% (33.2m) | **57.1%** (18.7m) | **+2.5 pts** |
| Terminal-Bench 4 | 63 | Gemini 4 Carbon | 49.5% (108.1m) | — | **57.1%** (107.9m) | **+7.6 pts** |
| TB Science | 70 | Claude Opus 5.5 | 54.3% (132.9m) | 49.5% (110.4m) | **55.2%** (129.7m) | **+0.9 pts** |
| TB Science | 70 | GPT-6-astra | 58.1% (35.3m) | 52.9% (68.2m) | **63.8%** (58.8m) | **+5.7 pts** |
| Agents' Last Exam | 105 | Claude Opus 5.5 | 62.2% (31.2m) | 63.9% (28.5m) | **66.5%** (25.7m) | **+4.3 pts** |
| Agents' Last Exam | 105 | GPT-6-astra | 63.6% (13.4m) | 60.3% (17.7m) | **67.5%** (14.4m) | **+3.9 pts** |
| OSWorld 2.1 | 108 | Claude Opus 5.5 | 74.9% (28.2m) | 77.7% (26.0m) | **80.1%** (15.5m) | **+5.2 pts · 1.8× faster** |
| OSWorld 2.1 | 108 | GPT-6-astra | 68.3% (23.2m) | 66.8% (27.4m) | **76.2%** (12.0m) | **+7.9 pts · 1.9× faster** |
| AutomationBench | 600 | Claude Opus 5.5 | 47.9% (1.0m) | 50.8% (1.3m) | **54.4%** (0.9m) | **+6.5 pts** |
| AutomationBench | 600 | GPT-6-astra | 44.8% (2.2m) | 43.8% (3.6m) | **49.5%** (2.0m) | **+4.7 pts** |

</details>

<br />

<p align="center">
  <img src="docs/assets/benchmark-cache-latency.png" alt="Umivo Prompt-Cache Preservation and Chrome Streaming Latency Studies" width="100%" />
</p>

> Full 94-request cache ledger: [`docs/cache-deepseek-2026-12-17.md`](docs/cache-deepseek-2026-12-17.md) · [`docs/cache-deepseek-2026-12-17.csv`](docs/cache-deepseek-2026-12-17.csv)

---

## Multi-Tenant Sandbox & Shared Read-Only Layer

<p align="center">
  <img src="docs/assets/architecture-sandbox.png" alt="Umivo Multi-Tenant Read-Only Container Architecture" width="100%" />
</p>

- **Crash-proof control plane:** `umivo.web_worker` starts under `python3 -s` on the immutable base interpreter—user `pip`/`npm` installs can never break the worker supervisor.
- **MCP Code Mode ([`mcp_code.py`](src/umivo/mcp_code.py)):** chains multiple MCP servers inside one async script turn instead of burning N round-trips and flooding context with raw JSON.
- **Zero-downtime handoff:** standby gateway preflight + live Docker worker adoption via `workers-state.json` without interrupting running turns or SSE streams.

---

## Open Research Frontier (500 – 2,000+ Turn Autonomy)

1. **Cache-Aware Self-Editing Memory** — pruning/restructuring `transcript.json` over 12–48 h runs without invalidating KV-cache prefixes.
2. **Minimal-Harness Co-Design** ([`freehand_study.py`](scripts/benchmark/freehand_study.py)) — mapping which primitives unlock frontier models vs. which heuristics quietly hurt pass rates.
3. **Unattended Closed-Loop Verification** — autonomous profiling, concurrency stress testing, and fault injection without reward hacking or local-fix drift.

---

## Quickstart & Reproduce

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Core gateway isolation, ReadonlyRootfs overlay venv, runtime & prompt-cache tests
pytest -q tests/test_web_gateway.py tests/test_runtime.py tests/test_sandbox.py tests/test_cache_consistency.py

# Offline Chrome streaming latency A/B & live prompt-cache study
PYTHONPATH=src python3 scripts/benchmark/latency_ab.py --local
PYTHONPATH=src python3 scripts/benchmark/cache_chats.py --live --runs 3

# Build shared read-only cloud worker image
docker build -f Dockerfile.web -t umivo-web:latest .
```

| Path | What's Inside |
| :--- | :--- |
| [`src/umivo/prompt.md`](src/umivo/prompt.md) & [`src/umivo/runtime/`](src/umivo/runtime/) | 237-word prompt, agent loop, 5 tools, output filter, adaptive cache keepalive |
| [`src/umivo/docker_runtime.py`](src/umivo/docker_runtime.py) & [`web_gateway.py`](src/umivo/web_gateway.py) | Stdlib Docker Unix-socket client, `ReadonlyRootfs`, `84 KiB` overlay venv, FIFO slot queue |
| [`src/umivo/mcp_code.py`](src/umivo/mcp_code.py) & [`src/umivo/sandbox/`](src/umivo/sandbox/) | MCP Code Mode + Linux/macOS/Windows OS sandboxing |
| [`scripts/benchmark/`](scripts/benchmark/) & [`docs/`](docs/) | Harness ablations, cache replay, Chrome latency A/B, raw CSV results |
| [`Dockerfile.web`](Dockerfile.web) & [`shared-python-requirements.txt`](shared-python-requirements.txt) | Shared read-only Python 3.12 + Node 22 + `uv` + Chromium base image |
| [`desktop/`](desktop/) & [`tests/`](tests/) | Electron app (macOS/Windows/Linux) + 230 automated test suites |

---

## License

MIT License — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
