# Umivo

**English** · [Русский](README.ru.md)

Umivo is a minimal agent execution harness, multi-tenant Linux sandbox runtime, and benchmark workbench for long-horizon software and systems engineering tasks.

Built on the [FreeHand](https://microsoft.github.io/FreeHand/) philosophy (MIT License — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)): keep the scaffold thin, let frontier models control strategy, execution, and context, and invest engineering effort in deterministic sandboxing, prompt-cache preservation, and verifiable telemetry.

---

## Architecture

### 1. Minimal Agent Harness (`src/umivo/`)
- **Single unified prompt ([`src/umivo/prompt.md`](src/umivo/prompt.md)):** the same concise English system prompt across models; switching models preserves prompt prefix structure.
- **Model-managed context:** conversation history lives in an editable `transcript.json` inside the session directory; automatic compaction is disabled by default so models decide what to prune or preserve.
- **Stable tool surface:** deterministic ordering (`bash`, `generate_image`, `browser`, `web_search`, `file_edit`) plus **MCP Code Mode** (`umivo mcp code`) for batching multi-server tool calls in a single turn.
- **Prompt-cache economics & telemetry:** per-turn token, cache-read, elapsed-time, and cost accounting appended inline to the loop; optional adaptive cache keepalive (`src/umivo/runtime/keepalive.py`).
- **Cross-session memory:** lightweight local global & per-project notes (`src/umivo/memory.py`) without hidden retrieval heuristics.

### 2. Multi-Tenant Linux & Docker Isolation (`src/umivo/docker_runtime.py`, `src/umivo/web_gateway.py`, `Dockerfile.web`)
Designed for running concurrent untrusted coding/research agents safely on a single Linux host:

```text
Shared Read-Only Base Image (umivo-web:latest, kernel ReadonlyRootfs=true)
├── Python 3.12 + 59 curated shared packages (numpy, pandas, scipy, matplotlib, Pillow, requests, openpyxl, ...)
├── Node.js 22 LTS + npm + npx
├── uv (Rust package manager)
├── Git + ripgrep + jq + LibreOffice + Poppler
└── Headless Chromium (/opt/ms-playwright)
    │
    ├── User 1 ─▶ /users/<id>/{workspace,home,tmp,env/{py,npm}} (RW, isolated UID, ~84 KiB empty overlay)
    ├── User 2 ─▶ /users/<id>/{workspace,home,tmp,env/{py,npm}} (RW, isolated UID, ~84 KiB empty overlay)
    └── User N ─▶ /users/<id>/{workspace,home,tmp,env/{py,npm}} (RW, isolated UID, ~84 KiB empty overlay)
```

- **Kernel-enforced read-only shared layer:** worker containers run as unprivileged per-user UID/GID with `CapDrop: ["ALL"]`, `no-new-privileges`, `ReadonlyRootfs: true`, bounded `/tmp` and `/var/tmp` tmpfs mounts, cgroups v2 CPU/RAM/PID/fsize limits, and `OomScoreAdj: 500`.
- **Zero-duplication per-user overlay:** each user gets an isolated `venv --system-site-packages --without-pip` (`env/py`) plus a tiny `pip` shim and dedicated `NPM_CONFIG_PREFIX` (`env/npm`). Common scientific/office dependencies resolve directly from the read-only image with zero disk duplication, while user-installed delta packages remain strictly isolated per user.
- **Crash-proof worker control plane:** `umivo.web_worker` starts under `python3 -s` on the immutable base interpreter so user packages cannot break the worker process.
- **Admission control & zero-downtime handoff:** atomic FIFO slot reservation, host RAM/disk pressure eviction, thin-provisioned per-user disk quotas with LRU cache pruning, and live container adoption across gateway rollouts.

### 3. Evaluation & Benchmark Suite (`scripts/benchmark/`)
Reproducible harnesses for measuring real agent & runtime behavior rather than synthetic toy prompts:
- **`scripts/benchmark/compare_harness.py` & `compare_report.py`** — head-to-head harness ablations with deterministic task verifiers (`tasks.py`, `check.py`).
- **`scripts/benchmark/cache_replay.py`, `cache_chats.py`, `cache_mixed.py`** — prompt-cache hit-rate, prefix stability, and recall measurements ([sample report](docs/cache-deepseek-2026-12-17.md)).
- **`scripts/benchmark/latency_ab.py`** — end-to-end streaming and time-to-first-token (TTFT) latency A/B profiling.
- **`scripts/benchmark/freehand_study.py`** — context/tool ablation experiments.

### 4. Interfaces
- **CLI / TUI:** `umivo` (`src/umivo/cli.py`, `src/umivo/tui.py`)
- **Cloud & Local Web UI:** `src/umivo/server.py`, `src/umivo/web_gateway.py`, `src/umivo/web/`
- **Desktop App:** Electron shell (`desktop/`) for macOS, Windows, and Linux

---

## Quickstart

### Local install (Python 3.10+)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# Launch CLI in any project directory
umivo
```

### Run tests
```bash
pytest -q tests/test_web_gateway.py tests/test_projects_api.py tests/test_runtime.py tests/test_sandbox.py
```

### Build the shared multi-tenant cloud container image
```bash
docker build -f Dockerfile.web -t umivo-web:latest .
```

---

## Repository Layout

| Path | Description |
| --- | --- |
| `src/umivo/prompt.md` | Unified minimal system prompt |
| `src/umivo/runtime/` | Agent loop, bash/browser/web_search/file_edit tools, output filtering, compaction, keepalive |
| `src/umivo/sandbox/` | OS-level sandboxing policies & wrappers (Linux bubblewrap/cgroups, macOS sandbox-exec, Windows) |
| `src/umivo/docker_runtime.py` | Stdlib-only Docker Engine Unix-socket client, `ReadonlyRootfs` worker spec, per-user overlay venv |
| `src/umivo/web_gateway.py` | Multi-tenant supervisor: UID isolation, FIFO slot queue, RAM/disk guards, zero-downtime handoff |
| `src/umivo/web/` | Local & cloud browser UI |
| `desktop/` | Electron desktop packaging for macOS, Windows, and Linux |
| `scripts/benchmark/` | Reproducible prompt-cache, latency, and harness ablation benchmarks |
| `shared-python-requirements.txt` | Curated read-only Python packages baked into `Dockerfile.web` |
| `tests/` | Unit, sandbox, gateway isolation, cache-economics, and browser E2E test suites |

---

## License

MIT License — see [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
