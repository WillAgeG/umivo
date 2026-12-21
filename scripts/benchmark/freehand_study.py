"""Live headless comparison with a pinned upstream checkout. Runs commands and consumes quota.

Use an isolated environment with a signed-in Umivo account, Chrome and Playwright.
The child runs in a temporary workspace and gets only a per-run relay ticket.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
from pathlib import Path

import compare_harness as bench

UPSTREAM = "deb58939a78916349ffe50c50deeae555c7e770f"
TASKS = ("suppliers", "middle", "ttl", "browser", "chunks", "code", "ranges", "noise")


CHALLENGE = ("quota", "fresh", "pointer", "streamcsv", "ttl", "chunks", "site", "noise")


def schedule(models, tasks, variants, rounds):
    for i in range(rounds):
        for j, task in enumerate(tasks):
            for offset in range(len(variants)):
                for k, model in enumerate(models):
                    yield model, variants[(offset + i + j + k) % len(variants)], task, i + 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True, help="Clean Microsoft FreeHand checkout")
    parser.add_argument("--baseline", type=Path, required=True, help="Original Umivo src/ for A, B, C")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--models", nargs="+", choices=bench.STUDY_MODELS, default=bench.STUDY_MODELS)
    parser.add_argument("--tasks", nargs="+", choices=(*TASKS, *CHALLENGE, "js"))
    parser.add_argument("--variants", nargs="+", choices=(*bench.STUDY, "v2"), default=bench.STUDY[:4])
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--challenge", action="store_true", help="Run the extended eight-task suite")
    parser.add_argument("--v2-binary", type=Path)
    args = parser.parse_args()
    if args.challenge and args.tasks:
        parser.error("Specify --challenge or --tasks.")
    args.tasks = args.tasks or (CHALLENGE if args.challenge else TASKS)
    if "v2" in args.variants:
        if not args.v2_binary or not args.v2_binary.is_file():
            parser.error("Supply --v2-binary for OpenCode.")
        version = subprocess.check_output([str(args.v2_binary.resolve()), "--version"], text=True)
        if version.strip().removeprefix("opencode ").removeprefix("v") != bench.VERSIONS["v2"]:
            parser.error("Expected OpenCode 2.5.1.")
    if args.rounds < 1 or args.workers < 1 or args.output.exists():
        parser.error("Use positive counts and a new output path.")
    if any(len(set(items)) != len(items) for items in (args.models, args.tasks, args.variants)):
        parser.error("Duplicate model, task or variant.")
    if not (args.baseline / "umivo/runtime/agent.py").is_file():
        parser.error("Point --baseline at a copy of the original src/ directory.")
    if "D" in args.variants:
        def git(*cmd):
            return subprocess.check_output(["git", "-C", str(args.upstream), *cmd], text=True).strip()
        if git("rev-parse", "HEAD") != UPSTREAM or git("status", "--porcelain", "--", "src"):
            parser.error(f"Supply clean FreeHand sources at {UPSTREAM}")
    sys.path.insert(0, str(bench.SRC))
    from umivo import umivo_cloud

    key = umivo_cloud.api_key()
    if not key:
        parser.error("Sign in to Umivo first.")

    def evaluate(job):
        model, name, task, idx = job
        params = argparse.Namespace(**vars(args), model=model, endpoint=bench.URL)
        bench.run(params, name, task, idx, key)

    jobs = schedule(args.models, args.tasks, args.variants, args.rounds)
    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(evaluate, jobs))


if __name__ == "__main__":
    main()
