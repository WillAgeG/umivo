"""Measure model attempts and actual tool work. Never retain prompts or deltas in the metrics."""
from __future__ import annotations

import statistics
import time

clock = time.perf_counter


def union_seconds(intervals):
    total = end = 0.0
    for start, stop in sorted(intervals):
        total += max(0, stop - max(end, start))
        end = max(end, stop)
    return total


def cache_pct(steps):
    counted = [s for s in steps if s.get("cached") is not None and s.get("input")]
    total = sum(s["input"] for s in counted)
    return round(100 * sum(s["cached"] for s in counted) / total, 2) if total else None


class Profile:
    def __init__(self, ctl):
        from umivo.runtime.providers import cache_read_tokens

        self.steps, self.tools, self.retries = [], [], []
        self.waits, self.model, self.work = [], [], []
        self.start = clock()
        agent = ctl.agent
        send, stream, call = agent._send_once, agent._on_stream, agent.call_model
        observe = agent.observer
        sending = agent.sending
        checkpoint = ctl.snaps.checkpoint_async
        current = None
        turn = 0

        def on_send(body, key, *args, **kwargs):
            if current is not None:
                current["api"] = {"input": "responses", "messages": "chat/completions"}.get(key, key)
                current["cap"] = body.get("max_output_tokens", body.get("max_tokens"))
            return sending(body, key, *args, **kwargs)

        def snapshot(*args, **kwargs):
            event = checkpoint(*args, **kwargs)
            wait = event.wait

            def measured_wait(*args, **kwargs):
                t = clock()
                try:
                    return wait(*args, **kwargs)
                finally:
                    self.waits.append((t, clock()))

            event.wait = measured_wait
            return event

        def on_stream(kind, data):
            if current is not None and kind.endswith(".delta") and data.get("delta"):
                elapsed = round(clock() - t0, 3)
                current.setdefault("ttft_s", elapsed)
                if kind in ("response.output_text.delta", "response.function_call_arguments.delta"):
                    current.setdefault("first_action_s", elapsed)
                elif "reasoning" in kind and not (
                        kind == "response.reasoning_text.delta" and agent._saw_reasoning_summary):
                    current["reasoning_chars"] += len(data["delta"])
            return stream(kind, data)

        t0 = 0.0

        def attempt(*args, **kwargs):
            nonlocal current, t0
            t0 = clock()
            current = {"step": turn, "reasoning_chars": 0}
            try:
                response = send(*args, **kwargs)
                usage = response.get("usage") or {}
                output = response.get("output") or []
                calls = (len(output.get("tool_calls") or []) if isinstance(output, dict)
                         else sum(it.get("type") == "function_call" for it in output))
                current.update(
                    status=response.get("status", "ok"), input=usage.get("input_tokens"),
                    cached=cache_read_tokens(usage),
                    output=usage.get("output_tokens"),
                    reasoning_tokens=(usage.get("output_tokens_details") or {}).get("reasoning_tokens"),
                    calls=calls,
                )
                current["cache_pct"] = cache_pct([current])
                return response
            except Exception as exc:
                current.update(status=type(exc).__name__, code=getattr(exc, "code", None))
                raise
            finally:
                current["seconds"] = round(clock() - t0, 3)
                if current.get("output") and "ttft_s" in current:
                    gen = current["seconds"] - current["ttft_s"]
                    if gen > 0:
                        current["gen_s"] = round(gen, 3)
                        current["tps"] = round(current["output"] / gen, 1)
                self.steps.append(current)
                print(current, flush=True)
                current = None

        def model_call():
            nonlocal turn
            turn += 1
            start = clock()
            try:
                return call()
            finally:
                self.model.append((start, clock()))

        def observer(kind, data):
            if kind == "retry":
                self.retries.append({k: data.get(k) for k in ("layer", "wait_s", "attempt", "status")})
            if observe:
                observe(kind, data)

        def measure(name, fn):
            def run(args, *a, **kw):
                start, info = clock(), {"step": turn, "name": name}
                if name == "browser":
                    info["action"] = args.get("action")
                    info["actions"] = [s.get("action") for s in args.get("actions") or [] if isinstance(s, dict)]
                try:
                    result = fn(args, *a, **kw)
                    if name in ("web_search", "generate_image"):
                        info["ok"] = result[1].get("ok")
                    if name == "web_search":
                        info["cached"] = result[1].get("cached")
                    return result
                finally:
                    stop = clock()
                    self.work.append((start, stop))
                    info["seconds"] = round(stop - start, 3)
                    self.tools.append(info)
                    print(info, flush=True)
            return run

        ctl.snaps.checkpoint_async = snapshot
        agent.sending = on_send
        agent._send_once, agent._on_stream, agent.call_model, agent.observer = attempt, on_stream, model_call, observer
        for name in ("browser", "file_edit", "bash", "web_search", "generate_image"):
            attr = f"_run_{name}_core" if name in ("web_search", "generate_image") else f"tool_{name}"
            setattr(agent, attr, measure(name, getattr(agent, attr)))

    def finish(self):
        wall = clock() - self.start
        gen = [s for s in self.steps if s.get("gen_s")]
        ttfts = [s["ttft_s"] for s in self.steps if "ttft_s" in s]
        model = union_seconds(self.model)
        wait = union_seconds(self.waits)
        tools = union_seconds(self.work + self.waits) - wait
        return dict(wall_s=round(wall, 3), model_s=round(model, 3), tools_s=round(tools, 3),
                    snapshot_wait_ms=round(1000 * wait, 2), overhead_s=round(wall - model - tools - wait, 3),
                    attempts=len(self.steps), output=sum(s.get("output") or 0 for s in self.steps),
                    tps=round(sum(s["output"] for s in gen) / sum(s["gen_s"] for s in gen), 1) if gen else None,
                    median_ttft_s=round(statistics.median(ttfts), 3) if ttfts else None,
                    cache_pct=cache_pct(self.steps), warm_cache_pct=cache_pct([s for s in self.steps if s["step"] > 1]),
                    steps=self.steps, tools=self.tools, retries=self.retries)
