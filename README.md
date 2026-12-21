# Umivo

**English** · [Русский](README.ru.md)

**A minimal agent execution harness, multi-tenant Linux/Docker sandbox runtime, and empirical evaluation workbench for long-horizon software and systems engineering.**

[![License: MIT](https://img.shields.io/badge/License-MIT-black.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-black.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/Test%20Suites-230%20modules-black.svg)](tests/)

---

## Why This Harness Exists (The Bitter Lesson for Agents)

Most agent frameworks were designed around 2024-era models: rigid state machines, mandatory planning phases, 20+ brittle single-purpose wrappers, hardcoded 30-second command timeouts, and blind automatic context compaction. As frontier models improved, those crutches turned into cages—breaking KV-cache prefixes, forcing hundreds of polling calls, and overriding better strategies the model already knows.

**Umivo** builds directly on the [Microsoft FreeHand](https://microsoft.github.io/FreeHand/) architecture (MIT License — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)) and extends it into a production multi-tenant systems harness with **zero-duplication container isolation**, **prompt-cache preservation**, **MCP Code Mode**, and **reproducible harness/latency/cache benchmarks**.

### Three Principles
1. **Model owns strategy, execution, and memory.** A single **237-word unified English system prompt** ([`src/umivo/prompt.md`](src/umivo/prompt.md)) across all models. No forced planning loops, no progress nags, model-chosen timeouts (`1–86,400 s`), and an editable `transcript.json` with auto-compaction **off by default**.
2. **Treat prompt-cache physics as a first-class systems constraint.** Unchanged prefixes stay byte-stable across turns and model switches; inline per-turn token/cache/cost/time metering lets the model reason about its own budget; adaptive cache keepalive preserves hot prefixes across long commands.
3. **Invest complexity in the OS & verification boundary, not prompt heuristics.** Kernel-enforced `ReadonlyRootfs` containers, deterministic per-user overlay environments (`84 KiB` empty footprint), cgroups v2 caps, zero-downtime gateway handoff, and verifier-backed benchmark harnesses.

| Dimension | Traditional Heavy Scaffolds | Umivo Harness |
| :--- | :--- | :--- |
| System prompt | 2,000–10,000+ tokens, model-specific | **237 words** unified across models (`src/umivo/prompt.md`) |
| Command timeout | Fixed 30–120 s (forces polling loops) | **Model-selected** `1 – 86,400 s` per call |
| Context management | Blind auto-summarization / masking | **Model-editable `transcript.json`**, auto-compaction off by default |
| Tool surface | 20–40 narrow GUI/file wrappers | **5 orthogonal tools** (`bash`, `file_edit`, `browser`, `web_search`, `generate_image`) + **MCP Code Mode** |
| Budget awareness | Hidden from the model | **Inline per-turn meter** (context size, input/output/cached tokens, cost, elapsed time) |
| Multi-tenant isolation | Writable fat containers or shared host | **Kernel `ReadonlyRootfs=true`** + `84 KiB` per-user overlay venv + cgroups v2 |

---

## Benchmarks & Empirical Results

We strictly separate **(A) the upstream FreeHand architecture baseline** that Umivo’s core loop preserves from **(B) Umivo’s own controlled empirical studies** reproducible directly from `scripts/benchmark/` and `docs/`.

### A. Why Minimal Harnesses Beat Heavy Scaffolds (FreeHand Baseline — 5 Domains, 946 Tasks)

On identical frontier models across **5 benchmarks (946 tasks)**, the minimal FreeHand harness architecture used in Umivo outperformed official first-party harnesses (**Codex**, **Claude Code**, **Gemini CLI**) as well as **OpenCode**, **Pi**, and **DeepSeek Harness** in **11 / 11 model-benchmark settings**, gaining **+5.1 percentage points on average** while cutting token/cost burn by **−45%**:

#### Accuracy (%) and Net Runtime (min) — Same Underlying Frontier Models

| Benchmark | Tasks | Model | First-Party Harness | DeepSeek Harness | FreeHand / Umivo Architecture | Delta vs. First-Party |
| :--- | ---: | :--- | :--- | :--- | :--- | :--- |
| **Terminal-Bench 4** | 63 | Claude Opus 5.5 | 54.9% (43.7m) | 57.5% (35.3m) | **61.9%** (39.4m) | **+7.0 pts** |
| **Terminal-Bench 4** | 63 | GPT-6-astra | 54.6% (19.0m) | 51.1% (33.2m) | **57.1%** (18.7m) | **+2.5 pts** |
| **Terminal-Bench 4** | 63 | Gemini 4 Carbon | 49.5% (108.1m) | — | **57.1%** (107.9m) | **+7.6 pts** |
| **TB Science** | 70 | Claude Opus 5.5 | 54.3% (132.9m) | 49.5% (110.4m) | **55.2%** (129.7m) | **+0.9 pts** |
| **TB Science** | 70 | GPT-6-astra | 58.1% (35.3m) | 52.9% (68.2m) | **63.8%** (58.8m) | **+5.7 pts** |
| **Agents’ Last Exam** | 105 | Claude Opus 5.5 | 62.2% (31.2m) | 63.9% (28.5m) | **66.5%** (25.7m) | **+4.3 pts** |
| **Agents’ Last Exam** | 105 | GPT-6-astra | 63.6% (13.4m) | 60.3% (17.7m) | **67.5%** (14.4m) | **+3.9 pts** |
| **OSWorld 2.1** | 108 | Claude Opus 5.5 | 74.9% (28.2m) | 77.7% (26.0m) | **80.1%** (15.5m) | **+5.2 pts · 1.8× faster** |
| **OSWorld 2.1** | 108 | GPT-6-astra | 68.3% (23.2m) | 66.8% (27.4m) | **76.2%** (12.0m) | **+7.9 pts · 1.9× faster** |
| **AutomationBench** | 600 | Claude Opus 5.5 | 47.9% (1.0m) | 50.8% (1.3m) | **54.4%** (0.9m) | **+6.5 pts** |
| **AutomationBench** | 600 | GPT-6-astra | 44.8% (2.2m) | 43.8% (3.6m) | **49.5%** (2.0m) | **+4.7 pts** |
| **5-Benchmark Average** | **946** | **Claude Opus 5.5** | **58.8%** | 59.9% | **63.6%** | **+4.8 pts** |
| **5-Benchmark Average** | **946** | **GPT-6-astra** | **57.9%** | 55.0% | **62.8%** | **+4.9 pts** |

*Concrete failure modes eliminated by the minimal harness:*
- **Model-chosen timeouts (`Terminal-Bench 4 · ctr-optimization`):** A fixed 30 s limit forced `mini-swe-agent` into **334 polling steps / 403 API calls / 60.32M tokens (USD 70.77)**. Letting the model pick a single 24-minute timeout finished in **42 calls / 0.72M tokens (USD 2.28 — 83× fewer tokens)**.
- **Scripted execution vs. per-click tool loops (`OSWorld 2.1 · GPT-6-astra`):** Per-click GUI scaffolding burned **430 calls / 76 min and failed**; batching via `bash` + cleaning stale screenshots finished in **139 calls / 21 min (3.6× faster)** and passed.

---

### B. Umivo’s Own Controlled Benchmarks (Reproducible in This Repo)

#### 1. Prompt-Cache Prefix Preservation Study ([`docs/cache-deepseek-2026-12-17.md`](docs/cache-deepseek-2026-12-17.md) · [raw CSV](docs/cache-deepseek-2026-12-17.csv))
94 live requests (**1,266,059 input tokens**, exact server/client ledger reconciliation) comparing Umivo before vs. after prefix-stability and cross-chat memory placement optimizations (`scripts/benchmark/cache_chats.py`):

| Scenario | Requests / version | Cache Hit Before | Cache Hit After | Uncached Input Tokens | Reduction |
| :--- | ---: | ---: | ---: | ---: | ---: |
| New chat, unchanged memory | 8 | 76.98% | **87.08%** | 20,139 → **11,303** | **−43.9%** |
| New chat, updated memory | 16 | 23.78% | **81.22%** | 133,334 → **32,846** | **−75.4%** |
| Continuation turns | 12 | 68.29% | **68.30%** | 60,516 → **60,489** | stable |
| **All chat requests** | **44** | **47.56%** | **67.83%** | **283,536 → 173,925** | **−38.7%** |
| **Chats + adaptive keepalive** | **47** | **55.14%** | **72.49%** | **284,010 → 174,113** | **−38.7%** |

*Honest note:* total wall-clock time on this 44-request run was `+2.52%` slower (`134.8 s → 138.2 s`), confirming the gain is strictly on token/cache economics rather than network RTT.

#### 2. Harness Dispatch & Zero-Throttle Streaming Latency (`scripts/benchmark/latency_ab.py`)
71 local trials in real Chrome with a mocked SSE model endpoint (removing internet/provider variance):

| Metric | Before (Paced Typewriter) | Umivo (Native rAF Streaming + Memoized Git Root) | Improvement |
| :--- | ---: | ---: | :--- |
| Open-chat harness prep → API dispatch | 12 ms | **12 ms** | zero-overhead hot path |
| Tail delay after final SSE chunk (~1,000 chars) | 950 ms | **1.6 ms** | **593× lower UI lag** |
| End-to-end display time (1 s streamed reply) | 2.02 s | **1.08 s** | **47% faster completion** |

#### 3. Multi-Tenant Sandbox Isolation & Shared Read-Only Layer (`Dockerfile.web`, `docker_runtime.py`)
Measured on production Linux containers (AWS EC2 `t3.xlarge`, 4 vCPU, 16 GiB RAM):
- **Concurrency & isolation:** **16 simultaneous isolated user containers** (`2 GiB RAM / 1.5 vCPU / 512 PIDs / 2 GiB fsize`, `CapDrop: ALL`, `no-new-privileges`, `OomScoreAdj: 500`) running mixed multi-file builds + headless Chromium screenshots with **0 errors / 0 OOMs**.
- **Shared read-only base + per-user overlay (`ReadonlyRootfs: true`):**
  - Production workspace audit revealed **42.7%** of user storage was duplicated Python libraries (`911.5 MiB` covered by 20 curated shared packages across just 7 active users).
  - Baking **Python 3.12 + 59 shared packages + Node.js 22 LTS + `uv` (Rust) + Git + Chromium + LibreOffice** into the read-only image and giving each user a `venv --system-site-packages --without-pip` (`env/py`) + `NPM_CONFIG_PREFIX` (`env/npm`) reduces each new user’s empty environment footprint to **84 KiB** (vs. ~15 MiB standard `venv` or ~400–640 MiB duplicated scientific libraries), with **0 bytes copied** on `pip install pandas requests` and kernel-enforced `EROFS` isolation on shared paths.

---

## Multi-Tenant Execution Architecture

```text
umivo.web_gateway (Admission Control · FIFO Slot Queue · Zero-Downtime Handoff · Disk/RAM Guards)
  │
  ▼  Docker Engine API over Unix socket (stdlib-only, zero external SDK)
Shared Read-Only Base Image (umivo-web:latest · kernel ReadonlyRootfs=true)
├── Python 3.12 + 59 shared packages (numpy, pandas, scipy, matplotlib, Pillow, requests, openpyxl, ...)
├── Node.js 22 LTS + npm + npx
├── uv (Rust package manager)
├── Git + ripgrep + jq + LibreOffice + Poppler
└── Headless Chromium (/opt/ms-playwright)
    │
    ├── Worker 1 (uid 10xxx · python3 -s control plane · CapDrop ALL · cgroups v2)
    │     └── RW mount: /users/<id>/{workspace,home,tmp,env/{py,npm}} + /cache (LRU-pruned)
    └── Worker N (strictly isolated · cannot see or mutate other users or shared base)
```

- **Crash-proof worker control plane:** `umivo.web_worker` boots via `python3 -s` on the immutable base interpreter so user-installed packages inside `env/py` or `~/.local` can never break the worker supervisor.
- **MCP Code Mode (`src/umivo/mcp_code.py`):** lets the model execute a single async JS/Python script across multiple MCP servers (`call("orders", ...)`, `call("prices", ...)`) in one `bash` turn instead of burning N round-trips and flooding context with raw JSON payloads.
- **Zero-downtime rolling upgrades:** standby gateway preflight + live container adoption via `workers-state.json` without interrupting active agent turns or open SSE streams.

---

## Open Research Problems We Are Pushing On

This repository is also the testbed for three unsolved bottlenecks in multi-day autonomous systems engineering (**500–2,000+ uninterrupted turns**):

1. **Cache-Aware Self-Editing Memory:** How can a model prune and reorganize its own `transcript.json` over 12–48 hour runs without invalidating KV-cache prefixes and blowing up token cost?
2. **Minimal-Harness Co-Design (`scripts/benchmark/freehand_study.py`):** Empirically mapping which harness primitives genuinely improve next-generation frontier models vs. which heuristics quietly hurt pass rates.
3. **Unattended Closed-Loop Verification:** Running agents for hours against real compilers, concurrency stress tests, fault injectors, and profilers without silent test-weakening or local-optimum loops.

---

## Quickstart & Reproducing Benchmarks

### Install & run core test suites (230 test modules)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Multi-tenant gateway, ReadonlyRootfs isolation, overlay venv, runtime & sandbox tests
pytest -q tests/test_web_gateway.py tests/test_projects_api.py tests/test_runtime.py tests/test_sandbox.py

# Prompt-cache consistency, keepalive, replay & output filter tests
pytest -q tests/test_cache_consistency.py tests/test_cache_replay.py tests/test_cache_keepalive.py tests/test_cache_economics_v2.py
```

### Run offline / live benchmarks
```bash
# Offline Chrome streaming & harness dispatch latency A/B
PYTHONPATH=src python3 scripts/benchmark/latency_ab.py --local

# Live prompt-cache prefix study (requires signed-in provider / API key)
PYTHONPATH=src python3 scripts/benchmark/cache_chats.py --live --runs 3

# Head-to-head harness ablation study against pinned upstream FreeHand
PYTHONPATH=src python3 scripts/benchmark/freehand_study.py --help
```

### Build the shared multi-tenant cloud container image
```bash
docker build -f Dockerfile.web -t umivo-web:latest .
```

---

## Repository Map

| Path | Role |
| :--- | :--- |
| [`src/umivo/prompt.md`](src/umivo/prompt.md) | 237-word unified system prompt |
| [`src/umivo/runtime/`](src/umivo/runtime/) | Core agent loop, `bash` / `browser` / `web_search` / `file_edit` / `generate_image`, output filter, compaction, adaptive cache keepalive |
| [`src/umivo/docker_runtime.py`](src/umivo/docker_runtime.py) | Stdlib-only Docker Engine Unix-socket client, `ReadonlyRootfs` worker spec, `84 KiB` per-user overlay venv |
| [`src/umivo/web_gateway.py`](src/umivo/web_gateway.py) | Multi-tenant supervisor: UID isolation, atomic FIFO slot queue, RAM/disk guards, zero-downtime handoff |
| [`src/umivo/mcp_code.py`](src/umivo/mcp_code.py) | MCP Code Mode: batching multi-server tool calls in a single turn |
| [`src/umivo/sandbox/`](src/umivo/sandbox/) | OS-level sandboxing (Linux bubblewrap/cgroups, macOS `sandbox-exec`, Windows) |
| [`scripts/benchmark/`](scripts/benchmark/) | Harness comparison (`compare_harness.py`, `freehand_study.py`), cache replay (`cache_chats.py`, `cache_replay.py`), latency A/B (`latency_ab.py`) |
| [`docs/cache-deepseek-2026-12-17.md`](docs/cache-deepseek-2026-12-17.md) | Full 94-request prompt-cache study + raw CSV ledger |
| [`Dockerfile.web`](Dockerfile.web) & [`shared-python-requirements.txt`](shared-python-requirements.txt) | Shared read-only base image definition |
| [`desktop/`](desktop/) | Electron desktop app for macOS, Windows, and Linux |
| [`tests/`](tests/) | 230 automated test modules (isolation, cache economics, concurrency, fault injection, UI/E2E) |

---

## License & Attribution

MIT License — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Core minimal-harness design builds on [Microsoft FreeHand](https://microsoft.github.io/FreeHand/).
