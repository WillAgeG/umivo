"""Summarize the counters in compare_harness.py JSONL files offline.

Adopts the public Harness Leaderboard method where it fits local runs: infra
failures are separated from task failures, pass_all / pass_any across rounds
get 95% Wilson intervals, harness pairs get a paired-over-tasks bootstrap, and
cost per pass is estimated from measured tokens with the built-in model price
(no reseller markup, no quota billing).
"""

import json
import math
import importlib.util
import random
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_AGENT_SPEC = importlib.util.spec_from_file_location(
    "bench_agent_pricing", HERE.parents[1] / "src" / "umivo" / "runtime" / "agent.py"
)
LABELS = {"before": "Umivo до", "after": "Umivo после", "oppi": "Oppi",
          "v1": "OpenCode 1.19.6", "v2": "OpenCode 2.5.1"}
TASK_LABELS = {"paging": "Страницы каталога", "stock": "Остатки", "labels": "Метки",
               "deps": "Граф сборки", "duration": "Длительность", "chunks": "Поток строк",
               "js": "Заказы JS", "csv": "Сводка CSV", "ranges": "Интервалы",
               "image": "Изображение", "ttl": "Кэш предложений", "browser": "Браузер", "code": "Тариф", "script": "Скрипт", "fetch": "WebFetch",
               "mcp": "MCP", "trace": "Конец лога", "middle": "Середина лога", "suppliers": "Поставщики"}


def deepseek_totals(rows):
    """All attempts, including failed ones. Umivo Pro rate snapshot, 2026-12-18 UTC."""
    steps = [s for row in rows for s in row["steps"]]
    if not steps or any(row["uncached"] is None or not row["steps"] for row in rows):
        raise ValueError("Missing usage, refusing to estimate quota")
    requested = "deepseek-v4.1-flash-1214"
    # Keep both identifiers. Apply this tariff only to the route actually requested.
    if any(s.get("requested_model", s.get("model")) != requested or
           s.get("model") not in (requested, "deepseek-v4-1-flash-261214") for s in steps):
        raise ValueError("This price snapshot only covers DeepSeek V4.1 Flash 1214")
    inputs = sum(s["input"] for s in steps)
    cached = sum(s["cached"] for s in steps)
    output = sum(s["output"] for s in steps)
    charges = [((s["input"] - s["cached"]) * 0.3 + s["cached"] * 0.006 + s["output"] * 1.2)
               * 0.5 * 0.89 / 1000 for s in steps]
    return dict(passed=sum(r["success"] for r in rows), runs=len(rows), requests=len(steps),
                seconds=sum(r["wall_s"] for r in rows), median=statistics.median(r["wall_s"] for r in rows),
                inputs=inputs, cached=cached, uncached=inputs-cached, output=output,
                cache_pct=100*cached/inputs if inputs else 0, units=sum(charges),
                rounded_units=sum(math.floor(u + 0.5) for u in charges))


def matched_usage(rows):
    """Compare only complete task-round blocks. A failed task with usage still counts."""
    names = {r["name"] for r in rows}
    groups = {}
    for r in rows:
        key = (r["task"], r["round"])
        group = groups.setdefault(key, set())
        if r["steps"] and r["uncached"] is not None:
            group.add(r["name"])
    excluded = {key for key, group in groups.items() if group != names}
    return [r for r in rows if (r["task"], r["round"]) not in excluded], sorted(excluded)


def batch_totals(rows):
    """Count runs with an ordered file mutation and fixture check, not generic multi-tool replies."""
    steps = [s for r in rows for s in r["steps"]]
    if not steps or any("edit_then_check" not in s for s in steps):
        return None
    return dict(runs=len(rows),
                edited=sum(any(s["edits"] for s in r["steps"]) for r in rows),
                paired=sum(any(s["edit_then_check"] for s in r["steps"]) for r in rows),
                replies=sum(s["edit_then_check"] for s in steps),
                checks=sum(s["checks"] for s in steps))


def show_quota(rows):
    print("## DeepSeek V4.1 Flash 1214 · оценка по ставкам Pro от 18.12.2026")
    print()
    rows, excluded = matched_usage(rows)
    if excluded:
        print("Исключены у всех участников раунды с неполными счётчиками — "
              + ", ".join(f"{task} №{n}" for task, n in excluded))
        print()
    print("| Харнесс | Успех | Всего, с | Медиана, с | Запросы | Ввод | Кэш | Доля | Вне кэша | Вывод | Ед. | С округлением |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for name, label in LABELS.items():
        subset = [r for r in rows if r["name"] == name]
        if subset:
            print(("| " + label + " | {passed}/{runs} | {seconds:.2f} | {median:.2f} | {requests} | {inputs} | "
                   "{cached} | {cache_pct:.2f}% | {uncached} | {output} | {units:.3f} | {rounded_units} |")
                  .format(**deepseek_totals(subset)))


def summarize(rows):
    groups = {}
    seen = set()
    for r in rows:
        key = (r["task"], r["name"])
        run = (*key, r["round"])
        if run in seen:
            raise ValueError(f"duplicate run {run}")
        seen.add(run)
        steps = r["steps"]
        if len(steps) != r["requests"]:
            raise ValueError(f"request count mismatch in {run}")
        if r["uncached"] is not None:
            if any(not 0 <= s["cached"] <= s["input"] for s in steps):
                raise ValueError(f"invalid counters in {run}")
            if r["uncached"] != sum(s["input"] - s["cached"] for s in steps):
                raise ValueError(f"cache mismatch in {run}")
        groups.setdefault(key, []).append(r)

    for (task, name), runs in groups.items():
        valid = [r for r in runs if r["success"]]
        counted = [r for r in valid if r["uncached"] is not None]
        complete = [r for r in valid if r["active_s"] is not None and all("ttft" in s for s in r["steps"])]

        def med(values):
            values = list(values)
            return statistics.median(values) if values else None

        times = [r["wall_s"] for r in valid]
        yield (
            task,
            name,
            len(runs),
            len(valid),
            len(counted),
            {
                "wall": med(times),
                "min": min(times, default=None),
                "max": max(times, default=None),
                "active": med(r["active_s"] for r in complete),
                "requests": med(r["requests"] for r in valid),
                "uncached": med(r["uncached"] for r in counted),
                "cache_pct": med(
                    100 * sum(s["cached"] for s in r["steps"]) / sum(s["input"] for s in r["steps"])
                    for r in counted
                    if sum(s["input"] for s in r["steps"])
                ),
                "initial": med(r["steps"][0]["input"] for r in counted),
                "hit": med(r["steps"][0]["cached"] for r in counted),
                "ttft_sum": med(sum(s["ttft"] for s in r["steps"]) for r in complete),
                "output": med(sum(s.get("output", 0) for s in r["steps"]) for r in counted),
                "uncached_min": min(r["uncached"] for r in counted) if counted else None,
                "uncached_max": max(r["uncached"] for r in counted) if counted else None,
            },
        )


def infra_failures(rows):
    """Infrastructure failures, including relay/provider errors mid-run."""
    failed = []
    for r in rows:
        if r["success"]:
            continue
        kind = r.get("failure_type")
        if kind is None:
            kind = "infrastructure" if not r["steps"] or any(
                s.get("error") or int(s.get("status", 200)) >= 400 for s in r["steps"]
            ) else "task"
        if kind == "infrastructure":
            failed.append((r["task"], r["name"], r["round"]))
    return failed


def wilson(k, n, z=1.959964):
    """95% Wilson interval for a proportion, in percent."""
    if not n:
        return None, None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, (c - h) * 100), min(100.0, (c + h) * 100)


def reliability(rows):
    """Per (task, harness): pass_all / pass_any shares with Wilson intervals."""
    groups = {}
    for r in rows:
        groups.setdefault((r["task"], r["name"]), []).append(r)
    out = []
    for (task, name), runs in sorted(groups.items()):
        rounds = sorted(r["round"] for r in runs)
        if len(rounds) != len(set(rounds)):
            raise ValueError(f"duplicate round in {(task, name)}")
        passed = [r["success"] for r in runs]
        n = len(passed)
        k_all = int(all(passed))
        k_any = int(any(passed))
        lo_all, hi_all = wilson(k_all, 1)
        lo_any, hi_any = wilson(k_any, 1)
        out.append({
            "task": task, "name": name, "rounds": n, "successes": sum(passed),
            "pass_all": k_all * 100, "pass_all_ci": (lo_all, hi_all),
            "pass_any": k_any * 100, "pass_any_ci": (lo_any, hi_any),
            "infra": infra_failures(runs),
        })
    return out


def load_pricing():
    """Per-million prices from the runtime table, without importing the agent."""
    if _AGENT_SPEC is None or _AGENT_SPEC.loader is None:
        return {}
    module = importlib.util.module_from_spec(_AGENT_SPEC)
    _AGENT_SPEC.loader.exec_module(module)
    return {name: {k: v for k, v in table.items() if k != "long"}
            for name, table in module.PRICING.items()}


def cost_estimates(rows, pricing):
    """Median tokens and estimated USD per run and per success from raw counters."""
    groups = {}
    for r in rows:
        groups.setdefault((r["task"], r["name"]), []).append(r)
    model = "deepseek-v4.1-flash-1214"
    for r in rows:
        for s in r["steps"]:
            if s.get("model"):
                model = s["model"]
    pr = pricing.get(model or "")
    if pr is None and model and ("deepseek-v4.1-flash" in model.lower() or model == "deepseek-v4-1-flash-261214"):
        pr = pricing.get("deepseek-v4.1-flash-1214") or pricing.get("deepseek-v4.1-flash")
    pr = pr or {}
    for (task, name), runs in sorted(groups.items()):
        valid = [r for r in runs if r["success"]]
        counted = [r for r in runs if r["uncached"] is not None]
        if not counted or not pr:
            continue

        def run_cost(r):
            inp = sum(s["input"] for s in r["steps"])
            cached = sum(s["cached"] for s in r["steps"])
            written = sum(s.get("cache_write", 0) for s in r["steps"])
            out = sum(s.get("output", 0) for s in r["steps"])
            return ((inp - cached - written) * pr["input"] + cached * pr.get("cached_input", 0)
                    + written * pr.get("cache_write", pr["input"]) + out * pr["output"])

        costs = [run_cost(r) for r in counted]
        successful_costs = [run_cost(r) for r in valid if r["uncached"] is not None]
        successes = len(valid)
        yield {"task": task, "name": name, "model": model,
               "cost_per_run": statistics.median(successful_costs) if successful_costs else None,
               "cost_per_pass": sum(costs) / successes if successes else None,
               "tokens_per_pass": sum(r["uncached"] + sum(s.get("output", 0) for s in r["steps"])
                                       for r in counted) / successes if successes else None}
def paired_bootstrap(rows, pair, samples=10000, seed=0):
    """Mean success-rate difference in pp with a 95% bootstrap CI over tasks.

    Only tasks that have runs on both harnesses are counted, like the board's
    paired comparison. Tasks are the resampling unit; round outcomes are
    averaged per task first.
    """
    groups = {}
    for r in rows:
        groups.setdefault((r["task"], r["name"]), []).append(r)
    a, b = pair
    per_task = {}
    for (task, name), runs in groups.items():
        if name not in (a, b):
            continue
        rates = [1.0 if r["success"] else 0.0 for r in sorted(runs, key=lambda x: x["round"])]
        per_task.setdefault(task, {})[name] = statistics.fmean(rates)
    tasks = sorted(t for t, d in per_task.items() if a in d and b in d)
    if not tasks:
        return None
    diffs = [per_task[t][a] - per_task[t][b] for t in tasks]
    rng = random.Random(seed)
    boots = [statistics.fmean(diffs[i] for i in rng.choices(range(len(tasks)), k=len(tasks))) for _ in range(samples)]
    q1, q2 = statistics.quantiles(boots, n=100)[2], statistics.quantiles(boots, n=100)[97]
    return {"pair": (a, b), "n_tasks": len(tasks), "mean_diff_pp": statistics.fmean(diffs) * 100,
            "ci": (q1 * 100, q2 * 100), "tied": q1 * 100 <= 0 <= q2 * 100,
            "skipped_tasks": sorted(set(per_task) - set(tasks))}


def num(value, fmt="g"):
    return "—" if value is None else format(value, fmt).replace(".", ",")


def fmt_ci(pair):
    lo, hi = pair
    return "—" if lo is None else f"[{num(lo, '.1f')}–{num(hi, '.1f')}]"


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: compare_report.py results.jsonl [--deepseek-pro] [--bootstrap=after,v2]", file=sys.stderr)
        raise SystemExit(2)
    results = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
    infra = infra_failures(results)
    pairs = []
    for arg in sys.argv[2:]:
        if arg.startswith("--bootstrap"):
            spec = arg.split("=", 1)[-1] if "=" in arg else ""
            pairs = [tuple(p.split(",", 1)) for p in spec.split(";") if "," in p]
    print(
        "| Задача | Харнесс | Успех | Счётчики | Полное время, с | Мин–макс, с | Запросы | Кэш, % | Вне кэша | Диапазон вне кэша | В работе, с | Ожидание, с | Первый вход | В кэше на старте |"
    )
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    rank = {name: i for i, name in enumerate(LABELS)}
    for task, name, n, k, counters, v in sorted(summarize(results), key=lambda item: (item[0], rank[item[1]])):
        label = LABELS[name]
        task = TASK_LABELS.get(task, task)
        print(
            f"| {task} | {label} | {k}/{n} | {counters}/{n} | {num(v['wall'], '.2f')} | "
            f"{num(v['min'], '.2f')}–{num(v['max'], '.2f')} | {num(v['requests'])} | {num(v['cache_pct'], '.1f')} | {num(v['uncached'])} | "
            f"{num(v['uncached_min'])}–{num(v['uncached_max'])} | "
            f"{num(v['active'], '.2f')} | {num(v['ttft_sum'], '.2f')} | {num(v['initial'])} | {num(v['hit'])} |"
        )
    print()
    print(f"Инфраструктурных отказов: {len(infra)}", end="")
    if infra:
        print(":", ", ".join(f"{LABELS.get(n, n)}/{t} круг {r}" for t, n, r in infra))
    else:
        print()
    print()
    print("## Надёжность по попыткам")
    print()
    print("| Задача | Харнесс | Попыток | Успехов | Все попытки | Интервал | Хотя бы одна | Интервал | Инфра-отказы |")
    print("|---|---|---:|---:|---:|---|---:|---|---:|")
    for r in sorted(reliability(results), key=lambda item: (item["task"], rank.get(item["name"], 9))):
        print(
            f"| {TASK_LABELS.get(r['task'], r['task'])} | {LABELS.get(r['name'], r['name'])} | {r['rounds']} | {r['successes']} | "
            f"{num(r['pass_all'], '.0f')}% | {fmt_ci(r['pass_all_ci'])} | {num(r['pass_any'], '.0f')}% | {fmt_ci(r['pass_any_ci'])} | "
            f"{len(r['infra'])} |"
        )
    if "--deepseek-pro" in sys.argv[2:]:
        print()
        show_quota(results)
        if batch_totals(results):
            print("\n## Правки и тесты в одном ответе\n")
            print("| Харнесс | Попытки | С правкой файла | С правкой и тестом вместе | Таких ответов | Команды тестов |")
            print("|---|---:|---:|---:|---:|---:|")
            for name, label in LABELS.items():
                t = batch_totals([r for r in results if r["name"] == name])
                if t:
                    print((f"| {label} | " + "{runs} | {edited} | {paired} | {replies} | {checks} |").format(**t))
    costs = list(cost_estimates(results, load_pricing()))
    if costs:
        print()
        print("## Оценочная стоимость модели")
        print()
        print("| Задача | Харнесс | Стоимость успешного запуска, $ | Токены на успех |")
        print("|---|---|---:|---:|")
        for c in costs:
            print(
                f"| {TASK_LABELS.get(c['task'], c['task'])} | {LABELS.get(c['name'], c['name'])} | "
                f"{num(c['cost_per_pass'], '.5f')} | {num(c['tokens_per_pass'], '.0f')} |"
            )
        print()
        print("Стоимость всех измеренных попыток по встроенному прайсу делится на число успехов.")
    for a, b in pairs:
        res = paired_bootstrap(results, (a, b))
        if not res:
            continue
        print()
        print(f"## Парное сравнение {LABELS.get(a, a)} − {LABELS.get(b, b)}")
        print()
        print(
            f"Средняя разница успеха {num(res['mean_diff_pp'], '.1f')} п.п. по {res['n_tasks']} общим задачам, "
            f"95% интервал {fmt_ci(res['ci'])} п.п. — "
            + ("харнессы статистически неразличимы на этой выборке." if res["tied"] else "разница выходит за интервал.")
        )
        if res["skipped_tasks"]:
            print("Задачи без попыток на одной из сторон пропущены:", ", ".join(res["skipped_tasks"]))
