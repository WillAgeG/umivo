"""Command line entry point: the interactive session, headless runs and the subcommands."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from umivo import __version__, modelmetadata, remotehost
from umivo.runtime import agent as runtime
from umivo.runtime import auth, osutil, providers, remote, shellenv

PROMPT = Path(__file__).resolve().parent / "prompt.md"
DIST = "umivo"                 # the distribution name; the command and the package are called umivo
SOURCE = "https://umivo.pro"     # where install.sh builds it from; not on PyPI yet
CHECK_MODEL = "gpt-6.1-sol"          # live checks use this model by default, not the benchmark model (gpt-6-astra)
# `umivo login <service>` saves an API key under the variable the provider reads it from.
KEY_SERVICES = {
    "umivo": ("Umivo", providers.CHAT, "UMIVO_API_KEY"),
    "openai": ("OpenAI", providers.RESPONSES, "OPENAI_API_KEY"),
    "anthropic": ("Anthropic", providers.ANTHROPIC, "ANTHROPIC_API_KEY"),
    "openrouter": ("OpenRouter", providers.CHAT, "OPENROUTER_API_KEY"),
    "gemini": ("Google Gemini", providers.CHAT, "GEMINI_API_KEY"),
    "deepseek": ("DeepSeek", providers.CHAT, "DEEPSEEK_API_KEY"),
    "kimi": ("Moonshot Kimi", providers.CHAT, "MOONSHOT_API_KEY"),
    "kimi-cn": ("Moonshot Kimi (CN)", providers.CHAT, "MOONSHOT_API_KEY"),
    "qwen": ("Alibaba Qwen", providers.CHAT, "DASHSCOPE_API_KEY"),
    "qwen-cn": ("Alibaba Qwen (CN)", providers.CHAT, "DASHSCOPE_API_KEY"),
    "zai": ("Z.ai GLM", providers.CHAT, "ZAI_API_KEY"),
    "zhipu": ("Zhipu GLM (CN)", providers.CHAT, "ZHIPU_API_KEY"),
    "minimax": ("MiniMax", providers.CHAT, "MINIMAX_API_KEY"),
    "minimax-cn": ("MiniMax (CN)", providers.CHAT, "MINIMAX_API_KEY"),
    "xai": ("xAI", providers.CHAT, "XAI_API_KEY"),
    "groq": ("Groq", providers.CHAT, "GROQ_API_KEY"),
    "mistral": ("Mistral", providers.CHAT, "MISTRAL_API_KEY"),
    "bedrock": ("Amazon Bedrock", providers.ANTHROPIC, "AWS_BEARER_TOKEN_BEDROCK"),
    "bedrock-openai": ("Bedrock (OpenAI API)", providers.CHAT, "AWS_BEARER_TOKEN_BEDROCK"),
    "azure": ("Azure OpenAI", providers.RESPONSES, "AZURE_OPENAI_API_KEY"),
    "azure-claude": ("Azure Foundry Claude", providers.ANTHROPIC, "ANTHROPIC_FOUNDRY_API_KEY"),
}
# services that take the person's Google Cloud sign-in instead of a key: `login` only names the project
GOOGLE_SERVICES = {"vertex": ("Google Vertex AI", providers.CHAT),
                   "vertex-claude": ("Vertex AI Claude", providers.ANTHROPIC)}
UNTRUSTED_HEADLESS = ("This folder is not trusted, so its AGENTS.md and project skills are left out. To load them, "
                      "run `umivo` here once and trust the folder.")
CHECK_TASK = ("This is a connectivity check of the Umivo harness. Call the bash tool with command "
              "'echo umivo-check && cat check_token.txt' right now, then reply with its output.")


def reasoning_round_trip(token: str, model: str, api_base: str) -> tuple[bool, str]:
    """Two direct calls: one that needs some reasoning, then one that sends its encrypted reasoning back."""
    import urllib.request

    def call(items: list[dict[str, Any]]) -> dict[str, Any]:
        body = {"model": model, "instructions": "You are a careful assistant.", "store": False, "stream": True,
                "reasoning": {"effort": "high"}, "include": ["reasoning.encrypted_content"], "input": items}
        req = urllib.request.Request(f"{api_base.rstrip('/')}/responses", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}",
                                              "User-Agent": runtime.Agent.user_agent})
        with urllib.request.urlopen(req, timeout=300) as resp:
            return runtime.read_stream(resp)

    def user(text: str) -> dict[str, Any]:
        return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}

    items = [user("A train leaves at 09:47 and arrives at 14:12; a second leg takes 2h55m after a 38-minute wait. "
                  "At what time does the trip end? Answer with the time only.")]
    first = call(items)
    kept = [{k: it[k] for k in ("type", "id", "summary", "encrypted_content") if k in it}
            for it in first.get("output", []) if it.get("type") == "reasoning" and it.get("encrypted_content")]
    if not kept:
        return False, "no encrypted reasoning item was returned"
    answer = [{"type": "message", "role": "assistant", "content": it.get("content", [])}
              for it in first["output"] if it.get("type") == "message"]
    second = call(items + kept + answer + [user("Add 1 hour 5 minutes to that. Time only.")])
    return second.get("status") == "completed", f"{len(kept)} item(s) returned and accepted on the next request"


def plan_line() -> str:
    return f"Using ChatGPT plan · Manage usage: {auth.USAGE_URL}"


# What a terminal or a copied key may bring along: bracketed-paste marks (ESC[200~), colour codes, a stray control
# character. A header cannot carry them, and the service then answers 400 without saying anything about the key.
ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]")
CONTROLS = re.compile(r"[\x00-\x1f\x7f]")


def read_secret(prompt: str) -> str:
    """A key typed without echo, or the first line of a pipe; never an argument, which the shell would record."""
    if sys.stdin.isatty():
        import getpass
        raw = getpass.getpass(prompt)
    else:
        raw = sys.stdin.readline()
    return CONTROLS.sub("", ESCAPES.sub("", raw)).strip()


def key_target(args: argparse.Namespace) -> tuple[str, str | None, str] | None:
    """What `login`/`logout` act on when it is an API key: (label, provider or None, variable name)."""
    if args.key_env:
        return args.key_env, None, args.key_env
    return KEY_SERVICES.get(args.service)


def save_key(label: str, provider: str | None, name: str, key: str, default: bool = False,
             service: str | None = None, places: dict[str, str] | None = None,
             model: str | None = None) -> tuple[list[str], bool]:
    """Save an API key under *name* in auth.json (nowhere else) and, when it is the only credential there is or
    *default* is set, make its provider (and service preset) the one new sessions use. Returns what to tell the
    person, and whether another provider/service is still the default."""
    from umivo import session
    store = auth.Store()
    from umivo.runtime import copilot
    others = store.has_login() or copilot.ready() or any(providers.api_key(v[2]) for v in KEY_SERVICES.values())
    store.set_api_key(name, key)
    said = [f"Saved in {store.path} (only your account can read it). It is used when "
            f"{name} is not set in the environment."]
    if provider is None:
        return said + [f'Name it in the settings that use it: "api_key_env": "{name}".'], False
    extra = session.service_settings(service or "", places, model)
    settings = session.load_settings()
    current = settings.get("provider") or providers.RESPONSES
    same_service = current == provider and all(settings.get(k) == v for k, v in extra.items() if k != "model")
    if default or (not same_service and not others):                # the only credential there is: use it
        dropped = session.set_default_provider(provider, extra)
        said.append(f"New sessions use {label}" + (f" (removed the previous provider's {', '.join(dropped)} from "
                                                   f"{session.settings_path()})." if dropped else "."))
        return said, False
    return said, not same_service


def read_line(prompt: str, offered: str = "") -> str:
    """A line typed at a terminal, or *offered* when nothing is typed or nobody is there to type it."""
    if not sys.stdin.isatty():
        return offered
    print(f"{prompt} [{offered}]: " if offered else f"{prompt}: ", end="", flush=True)
    return sys.stdin.readline().strip() or offered


def ask_places(args: argparse.Namespace, label: str) -> dict[str, str] | None:
    """The places the service's address leaves open, from the flags or typed at a terminal; None (said why) when one
    is missing or malformed."""
    from umivo import session
    places: dict[str, str] = {}
    for place, offered in ({} if args.key_env else session.service_places(args.service)).items():
        places[place] = (getattr(args, place, None) or read_line(f"{label} {place}", offered)).strip()
        problem = session.place_problem(place, places[place])
        if problem:
            print(problem + (f" Pass --{place}." if not places[place] else ""), file=sys.stderr)
            return None
    return places


def login_google(args: argparse.Namespace) -> int:
    """Point new sessions at a Vertex AI service in the person's project. Nothing is saved but that: requests are
    signed with their Google Cloud sign-in, which Google's own tools keep."""
    from umivo import session
    label, provider = GOOGLE_SERVICES[args.service]
    problem = auth.google_problem()
    if problem == auth.GOOGLE_INSTALL:
        print(problem, file=sys.stderr)
        return 1
    try:
        places = ask_places(args, label)
    except KeyboardInterrupt:
        print()
        return 1
    if places is None:
        return 1
    dropped = session.set_default_provider(provider, session.service_settings(args.service, places))
    print(f"New sessions use {label} in the project {places['project']}" + (
        f" (removed the previous provider's {', '.join(dropped)} from {session.settings_path()})." if dropped else "."))
    if problem:
        print(problem, file=sys.stderr)
    return 0


def login_key(args: argparse.Namespace, label: str, provider: str | None, name: str) -> int:
    from umivo import session
    preset = {} if args.key_env else session.SERVICES.get(args.service) or {}
    model = None
    try:
        places = ask_places(args, label)
        if places is None:
            return 1
        if preset.get("deployment"):
            model = (args.deployment or read_line(f"{label} deployment name", str(preset.get("model") or ""))).strip()
    except KeyboardInterrupt:
        print()
        return 1
    try:
        key = read_secret(f"{label} API key (not shown): ")
    except (EOFError, KeyboardInterrupt):
        print()
        return 1
    if not key:
        print("No key given; nothing was saved.", file=sys.stderr)
        return 1
    said, other_default = save_key(label, provider, name, key, default=args.default, service=args.service,
                                   places=places, model=model)
    print("\n".join(said))
    if other_default:
        extra = session.service_settings(args.service or "", places, model)
        flags = f"--provider {provider}" + (
            f" --api-base {extra['api_base']} --api-key-env {name}" if extra.get("api_base") else "") + (
            f" --model {extra['model']}" if preset.get("deployment") else "")
        print(f"Use it with `umivo {flags}`, or make it the default: `umivo login {args.service} --default`.")
    return 0


def remote_sign_in(port: int = auth.DEFAULT_PORT) -> str | None:
    """On a machine reached over SSH, or in a container, the browser that signs in is on another computer, and the
    sign-in ends at 127.0.0.1 on this one, which that browser cannot reach. What to do about it, or None here."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return (f"This is a remote machine: the sign-in ends at 127.0.0.1:{port} here. Forward that port from "
                f"your own computer first (ssh -L {port}:127.0.0.1:{port} <this host>), then open the link there.")
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return (f"This is a container: the sign-in ends at 127.0.0.1:{port} inside it, which your browser cannot "
                "reach. Sign in on your own machine instead (see docs/container.md), or publish the port.")
    return None


def login_copilot(args: argparse.Namespace) -> int:
    from umivo.runtime import copilot
    if not getattr(args, "allow_plaintext", False):
        # Asked before the device code, so that an authorization on GitHub is never thrown away by a later "no".
        print(copilot.storage_notice())
        if not sys.stdin.isatty():
            print("Copilot sign-in needs your agreement to that: pass --allow-plaintext, or use a supported "
                  "environment token; see docs/copilot.md.", file=sys.stderr)
            return 1
        try:
            agreed = input("Keep the sign-in in that file? [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            agreed = False
        except KeyboardInterrupt:
            print("\nSign-in cancelled.", file=sys.stderr)
            return 130
        if not agreed:
            print("Nothing was saved.")
            return 1

    def notify(message: dict) -> None:
        data = message.get("login")
        if data:
            print(f"Open {data['url']} and enter code {data['code']}.", flush=True)
            if not args.no_browser:
                import webbrowser
                webbrowser.open(data["url"])
    try:
        print("Starting the official Copilot runtime (first use may download it).", flush=True)
        result = copilot.invoke("login", notify=notify, timeout=600, data={"allow_plaintext": True})
        if not result.get("authenticated"):
            print("GitHub Copilot sign-in was not completed.", file=sys.stderr)
            return 1
    except copilot.CopilotError as exc:
        print(f"Copilot sign-in failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nSign-in cancelled.", file=sys.stderr)
        return 130
    print(f"Signed in with GitHub Copilot as {result.get('login') or 'your GitHub account'}.")
    print("Requests use your Copilot subscription and are subject to its usage limits and billing.")
    if args.default:
        from umivo import session
        session.set_default_provider(providers.COPILOT)
    else:
        print("Use `umivo --provider copilot`, or sign in with --default for new sessions.")
    return 0


def login_umivo(args: argparse.Namespace) -> int:
    from umivo import umivo_cloud as umivo
    if getattr(args, "api_key", False) or (not sys.stdin.isatty() and not getattr(args, "phone", None)):
        try:
            key = read_secret("Umivo API key (not shown): ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 1
        if not key:
            print("No key given; nothing was saved.", file=sys.stderr)
            return 1
        try:
            done = umivo._finish_sign_in(key, activate=True)
        except umivo.UmivoError as exc:
            print(f"Не удалось войти в Umivo: {exc}", file=sys.stderr)
            return 1
        user = done.get("user") or {}
        sub = done.get("subscription") or {}
        who = user.get("email") or user.get("phone_display") or user.get("display_name") or "аккаунт Umivo"
        plan = sub.get("plan_title") or sub.get("plan_code") or "Free"
        print(f"Выполнен вход в Umivo ({who}, тариф: {plan}).")
        print(f"Шлюз: {done.get('gateway_url')} · модель по умолчанию: {done.get('default_model')}")
        return 0
    phone = (getattr(args, "phone", None) or "").strip()
    try:
        if phone:
            started = umivo.start_phone(phone)
            bot_link = started.get("bot_deep_link") or ""
            bot_user = started.get("bot_username") or "umivoai"
            print(f"Подтвердите номер {started.get('phone_display') or phone} в Telegram (@{bot_user}):")
            if bot_link:
                print(f"  {bot_link}")
                if not args.no_browser:
                    import webbrowser
                    webbrowser.open(bot_link)
            print("Ожидаю подтверждение в Telegram… (Ctrl+C для отмены)")
            exchange_code = umivo.wait_phone_exchange(str(started["challenge_id"]))
            done = umivo.complete_phone(exchange_code, activate=True)
        else:
            port = 0 if args.port == auth.DEFAULT_PORT else args.port
            hint = remote_sign_in(port) if port else None
            if hint:
                print(hint, file=sys.stderr)

            def open_url(url: str) -> None:
                print(f"Откройте ссылку для входа в Umivo через Google:\n  {url}")
                if not args.no_browser and not hint:
                    import webbrowser
                    webbrowser.open(url)

            done = umivo.login_google(open_browser=open_url, port=port, activate=True)
    except KeyboardInterrupt:
        print("\nВход в Umivo отменён.", file=sys.stderr)
        return 130
    except umivo.UmivoError as exc:
        print(f"Не удалось войти в Umivo: {exc}", file=sys.stderr)
        return 1
    user = done.get("user") or {}
    sub = done.get("subscription") or {}
    who = user.get("email") or user.get("phone_display") or user.get("display_name") or "аккаунт Umivo"
    plan = sub.get("plan_title") or sub.get("plan_code") or "Free"
    print(f"Выполнен вход в Umivo ({who}, тариф: {plan}).")
    print(f"Шлюз: {done.get('gateway_url')} · модель по умолчанию: {done.get('default_model')}")
    if done.get("models"):
        print(f"Доступные модели ({len(done['models'])}): {', '.join(done['models'][:10])}")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    if args.service == "umivo" and not args.key_env:
        return login_umivo(args)
    if args.service == "copilot" and not args.key_env:
        return login_copilot(args)
    if args.service in GOOGLE_SERVICES and not args.key_env:
        return login_google(args)
    target = key_target(args)
    if target:
        return login_key(args, *target)
    store = auth.Store()
    hint = remote_sign_in(args.port)
    if hint:
        print(hint, file=sys.stderr)
    try:
        acct, first = auth.login(store, new_account=args.new_account, port=args.port,
                                 open_browser=(lambda url: None) if args.no_browser or hint else None)
    except auth.AuthError as exc:
        print(f"Sign-in failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:                        # Ctrl+C while waiting for the browser is a cancel, not a crash
        print("\nSign-in cancelled.", file=sys.stderr)
        return 130
    print(f"Signed in with ChatGPT as {acct.get('email') or acct['subject']}.")
    if not acct.get("plan_usage"):
        print("Plan usage was not granted, so Umivo cannot use your ChatGPT plan with this sign-in. Run "
              "`umivo login` again and allow it, or use your own API key (`umivo login openai`).")
        return 1
    if first:
        print("\nYou're using your ChatGPT plan\n"
              "Umivo's requests count toward your ChatGPT plan usage. You can cap Umivo's weekly share or check "
              f"your usage at {auth.USAGE_URL}\n")
    print(plan_line())
    if args.default:
        from umivo import session
        session.set_default_provider(providers.RESPONSES)
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    if args.service == "umivo" and not args.key_env:
        from umivo import umivo_cloud as umivo
        print("Вышли из Umivo; локальный ключ удалён." if umivo.logout() else "Вход в Umivo не выполнен.")
        return 0
    if args.service == "copilot" and not args.key_env:
        from umivo.runtime import copilot
        try:
            result = copilot.invoke("logout")
        except copilot.CopilotError as exc:
            print(f"Copilot sign-out failed: {exc}", file=sys.stderr)
            return 1
        print("Removed the active Copilot-managed sign-in. Credentials are managed by the official SDK runtime.")
        if result.get("authenticated"):
            print("Another credential source remains active; check COPILOT_GITHUB_TOKEN, GH_TOKEN and gh auth.")
        print("To revoke authorization, use GitHub Settings > Applications > Authorized OAuth Apps.")
        return 0
    store = auth.Store()
    target = key_target(args)
    if target:
        print(f"Removed the saved {target[0]} API key." if store.set_api_key(target[2], None)
              else f"No {target[0]} API key is saved.")
        return 0
    if not store.active() or not store.active().get("refresh_token"):
        print("Not signed in.")
        return 0
    if auth.logout(store):
        print("Signed out; the refresh token was revoked.")
    else:
        print("Signed out locally, but revocation could not be confirmed. To be sure, disconnect Umivo in ChatGPT "
              "Settings > Security and login > Sign in with ChatGPT.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Every credential Umivo could use, without showing any of them."""
    import os

    from umivo import session
    store = auth.Store()
    acct = store.active()
    signed_in = bool(acct and acct.get("refresh_token"))
    if signed_in:
        print(f"Signed in with ChatGPT as {acct.get('email') or acct['subject']}")
        if acct.get("plan_usage"):
            print(plan_line())
        else:
            print("Plan usage is not enabled for this sign-in; run `umivo login` again and allow it.")
        left = float(acct.get("expires_at") or 0) - time.time()
        print(f"Access token: {'valid for %d min' % (left // 60) if left > 0 else 'expired'} (refreshed automatically)")
    else:
        print("Not signed in with ChatGPT (`umivo login`).")
    saved = store.api_keys()
    names = sorted({v[2] for v in KEY_SERVICES.values()} | set(saved))
    found = [(n, "environment" if os.environ.get(n) else "saved") for n in names if os.environ.get(n) or n in saved]
    for name, where in found:
        print(f"API key {name}: {where}")
    if not found:
        print("No API keys (`umivo login openai`, `umivo login anthropic`, or the environment).")
    from umivo.runtime import copilot
    copilot_ready = copilot.ready()
    if copilot_ready:
        print("GitHub Copilot: configured (official runtime verifies credentials when used).")
    settings = session.load_settings()
    print(f"Provider of new sessions: {settings.get('provider') or providers.RESPONSES}"
          + (" (through the gateway in config.json)" if session.gateway() else ""))
    print(f"Credentials: {store.path}")
    return 0 if signed_in or found or copilot_ready else 1


def cmd_models(args: argparse.Namespace) -> int:
    """The models of the provider new sessions use (or --provider), with whatever credential a session would."""
    from umivo import connections, session
    if getattr(args, "sync", False):
        try:
            count = session.sync_catalog(url=args.catalog_url or None)
        except Exception as exc:  # noqa: BLE001
            print(f"Could not sync model catalog: {exc}", file=sys.stderr)
            return 1
        if count:
            print(f"Synced {count} model entries into {auth.home() / 'models.json'}.")
        else:
            print("Catalog sync is disabled (`model_catalog_url` is empty/null) or returned no entries.")
        return 0
    settings, gw = session.load_settings(), None if args.provider else session.gateway()
    name = args.provider or settings.get("provider") or providers.RESPONSES
    if name == providers.COPILOT:
        from umivo.runtime import copilot
        try:
            result = copilot.invoke("models")
            copilot.remember(result["status"])
        except copilot.CopilotError as exc:
            print(f"Could not list Copilot models: {exc}", file=sys.stderr)
            return 1
        for model in result["models"]:
            print(model["slug"])
        return 0
    prov = providers.get(name)
    mine = (settings.get("provider") or providers.RESPONSES) == name     # api_base and the key variable are its own
    base = str((gw or {}).get("api_base") or (mine and settings.get("api_base")) or prov.api_base)
    env = str(providers.key_env({"api_base": base, "api_key_env": (gw or {}).get("api_key_env")
                                 or (mine and settings.get("api_key_env"))}, prov) or "")
    if not base:
        print('This provider has no address of its own: set "api_base" in config.json.', file=sys.stderr)
        return 1
    try:
        if name == providers.RESPONSES and not gw and auth.Store().has_login():
            # Not shortened: the server rotates the refresh token before it answers, so a refresh cut off at 5 s
            # leaves a retired token behind and the next refresh signs the person out.
            token = auth.Store().access_token()
            models = auth.list_models(token, base)
            session.refresh_models(token, base, timeout=5)
        else:
            key = providers.api_key(env)
            if not key and base.rstrip("/") == prov.api_base.rstrip("/"):
                print(session.credentials_problem({"provider": name}) or f"Set {env}.", file=sys.stderr)
                return 1
            if name == providers.ANTHROPIC:
                models = [{"slug": m["slug"], "name": m.get("display_name") or m["slug"]}
                          for m in session.refresh_models(key, base, name, timeout=5)]
            else:
                models = auth.list_models(key, base)
    except Exception as exc:  # noqa: BLE001  (a sign-in problem, the network, a service without a model list)
        _, message = connections.discovery_error(exc)
        print(message, file=sys.stderr)
        return 1
    for m in models:
        print(m["slug"] if m["name"] == m["slug"] else f"{m['slug']}  ({m['name']})")
    return 0


def _tool_outputs(items: list[dict[str, Any]], prov_name: str) -> list[str]:
    if prov_name == providers.RESPONSES:
        return [str(i.get("output") or "") for i in items if i.get("type") == "function_call_output"]
    if prov_name == providers.ANTHROPIC:
        return [str(b.get("content") or "") for i in items
                if i.get("role") == "user" and isinstance(i.get("content"), list)
                for b in i["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
    return [str(i.get("content") or "") for i in items if i.get("role") == "tool"]


def _effort_allowed(config: dict[str, Any], model: str, effort: str) -> bool:
    from umivo import session
    offered = session.model_efforts(config, model)
    if effort in offered:
        return True
    print(f"{model} takes the reasoning effort {', '.join(offered)}." if offered else
          f"The reasoning effort of {model} cannot be set.", file=sys.stderr)
    return False


def cmd_check(args: argparse.Namespace) -> int:
    """Live check of a provider or the ChatGPT sign-in: model list, then a tiny agent run that streams, calls bash,
    carries reasoning and harness status messages across requests, and finishes."""
    from umivo import session as sess
    ok = True

    def report(passed: bool, text: str) -> None:
        nonlocal ok
        ok = ok and passed
        print(f"  {'✓' if passed else '✗'} {text}")

    service = getattr(args, "service", None) or ""
    try:
        preset = {**(sess.SERVICES.get(service) or {}), **sess.service_settings(service)}
    except ValueError as exc:                               # an Azure resource: only the person can name it
        if not getattr(args, "api_base", None):
            print(f"{exc} Pass --api-base with the service's address.", file=sys.stderr)
            return 2
        preset = {k: v for k, v in (sess.SERVICES.get(service) or {}).items() if k != "api_base"}
    model_arg = getattr(args, "model", None) or getattr(args, "session_model", None)
    overrides = {k: v for k, v in (
        ("provider", getattr(args, "provider", None) or preset.get("provider")),
        ("api_base", getattr(args, "api_base", None) or preset.get("api_base")),
        ("api_key_env", getattr(args, "api_key_env", None) or preset.get("api_key_env")),
        ("model", model_arg or preset.get("model")),
    ) if v}
    cfg = sess.new_config(Path.cwd(), interactive=False, overrides=overrides)
    prov_name = str(cfg.get("provider") or providers.RESPONSES)
    store = auth.Store()
    acct = store.active()
    use_chatgpt = (prov_name == providers.RESPONSES
                   and str(cfg.get("api_base") or "").rstrip("/") == runtime.DEFAULT_CONFIG["api_base"].rstrip("/")
                   and bool(acct and acct.get("refresh_token")) and not overrides.get("api_key_env"))
    if use_chatgpt:
        assert acct is not None
        print(f"Umivo {__version__} check: Sign in with ChatGPT as {acct.get('email') or acct['subject']}")
        print(f"  {plan_line()}")
        print("  This sends a few small requests on your ChatGPT plan.")
        try:
            token = store.access_token()
            models = auth.list_models(token, runtime.DEFAULT_CONFIG["api_base"])
        except Exception as exc:  # noqa: BLE001
            report(False, f"listing models failed: {exc}")
            return 1
        slugs = [m["slug"] for m in models]
        report(bool(slugs), f"{len(slugs)} models available: {', '.join(slugs[:12]) or 'none'}")
        model = model_arg or (CHECK_MODEL if CHECK_MODEL in slugs else (slugs[0] if slugs else None))
        if not model:
            return 1
        run_cfg: dict[str, Any] = {"auth": "chatgpt"}
    else:
        problem = sess.credentials_problem(cfg)
        if problem:
            print(problem, file=sys.stderr)
            return 1
        base = str(cfg.get("api_base") or "")
        env = str(cfg.get("api_key_env") or "")
        key = providers.api_key(env)
        print(f"Umivo {__version__} check: {prov_name} at {base}")
        slugs = []
        try:
            if prov_name == providers.COPILOT:
                from umivo.runtime import copilot
                result = copilot.invoke("models")
                copilot.remember(result["status"])
                listed = result["models"]
            else:
                listed = sess.refresh_models(key or "", base, prov_name)
            slugs = [str(m.get("slug")) for m in listed if m.get("slug")]
            report(bool(slugs), f"{len(slugs)} models listed (sample: {', '.join(slugs[:6]) or 'none'})")
        except Exception as exc:  # noqa: BLE001
            print(f"  · model list skipped ({exc})")
        model = str(cfg.get("model") or (slugs[0] if slugs else ""))
        if not model:
            print("Pass --model MODEL (none configured and model list returned none).", file=sys.stderr)
            return 1
        run_cfg = dict(cfg)

    effort = args.session_effort
    if effort is not None:
        if not _effort_allowed(cfg, model, effort):
            return 2
    elif model == cfg.get("model"):
        effort = cfg["reasoning_effort"]
    else:
        effort = sess.model_changes(cfg, model).get("reasoning_effort", cfg["reasoning_effort"])
    run_cfg.update(model=model, reasoning_effort=effort, max_turns=6)

    print(f"  model for the run: {model} (reasoning effort {effort})")
    events: Counter[str] = Counter()
    with tempfile.TemporaryDirectory(prefix="umivo-check-") as td:
        sdir, work = Path(td) / "session", Path(td) / "work"
        sdir.mkdir()
        work.mkdir()
        (work / "check_token.txt").write_text("ok\n", encoding="utf-8")
        shutil.copyfile(PROMPT, sdir / "prompt.md")
        ctx_prefix = sess.context_block(work, project=False)
        (sdir / "task.md").write_text(ctx_prefix + CHECK_TASK + "\n", encoding="utf-8")
        (sdir / "config.json").write_text(json.dumps({**run_cfg, "workdir": str(work)}), encoding="utf-8")
        agent = runtime.Agent(sdir)
        agent._pending_context_prefix_len = len(ctx_prefix)
        agent.log_to_stderr = False
        agent.stream_listener = lambda kind, data: events.update([kind])
        rc = agent.run()
        meta = json.loads((sdir / ".state" / "meta.json").read_text(encoding="utf-8"))
        items = json.loads((sdir / "transcript.json").read_text(encoding="utf-8"))["items"]

    done = meta["status"] == "done"
    report(done, f"agent run: status {meta['status']} after {meta['model_calls']} model calls"
           + ("" if done else f" — {str(meta.get('finish_summary'))[:600]}"))
    report(events["response.completed"] >= 1 and events["response.output_item.done"] >= 1,
           f"streaming: {events['response.completed']} completed responses, {sum(events.values())} events")
    outputs = _tool_outputs(items, prov_name)
    report(any("umivo-check" in o for o in outputs), "function tool call (bash) accepted and executed")
    if use_chatgpt:
        try:
            passed, detail = reasoning_round_trip(store.access_token(), model, runtime.DEFAULT_CONFIG["api_base"])
        except Exception as exc:  # noqa: BLE001
            passed, detail = False, f"failed: {exc}"
        report(passed, f"encrypted reasoning round trip: {detail}")
        developer = [i for i in items if i.get("role") == "developer"]
        report(bool(developer) and done and meta["model_calls"] >= 2,
               f"developer-role status messages accepted ({len(developer)} in the transcript)")
    else:
        report(done and meta["model_calls"] >= 2,
               f"multi-turn tool + status round trip accepted ({meta['model_calls']} model calls)")
    print(f"  tokens: input {meta['input_tokens']:,} ({runtime.format_cache_summary(meta, for_status_line=True)}), output {meta['output_tokens']:,}")
    print("All checks passed." if ok and rc == 0 else "Some checks failed.")
    return 0 if ok and rc == 0 else 1


def ask_trust(cwd: Path) -> bool | None:
    """The first time in a folder: whether the person trusts what is in it. None when they backed out."""
    from umivo import session, style, tui
    palette = style.PALETTES[style.detect(session.load_settings().get("theme"))]
    rows = [("Yes, I trust this folder", "its AGENTS.md and project skills are loaded"),
            ("No", "its AGENTS.md and project skills are left out")]
    pick = tui.select("Do you trust the files in this folder?", rows, style=style.pt_style(palette), filterable=False,
                      subtitle=f"{session.project_key(cwd)}\n Either way, commands run with your permissions: Umivo "
                               "has no sandbox. Use a container for code you do not trust.")
    if pick is None:
        return None
    session.set_trust(cwd, pick == 0)
    return pick == 0


def run_print(task: str, cwd: Path, overrides: dict[str, Any], as_json: bool = False, *, cont: bool = False,
              resume: str | None = None, fork: bool = False, probe: dict[str, Any] | None = None) -> int:
    """Headless: one task, activity on stderr, the model's final reply on stdout. With *cont* or *resume* the
    task is the next message of an earlier session (with *fork*, of a copy of it); `-` reads the task from standard
    input."""
    from rich.console import Console

    from umivo import session, ui, usercommands

    def startup_error(problem: str) -> int:
        print(problem, file=sys.stderr)
        if as_json:
            print(json.dumps({"type": "result", "status": "error", "summary": problem}), flush=True)
        return 2

    if task.strip() == "-":
        task = sys.stdin.read()
    if not task.strip():
        return startup_error("No task: give it after -p, or use `-p -` and write it to standard input.")
    d: Path | None = None
    if resume:
        d = session.find(resume)
        if d is None:
            return startup_error(f"No single session matches {resume!r} (see `umivo sessions --all`).")
    elif cont or resume is not None:
        found = session.for_cwd(cwd, interactive_only=False)
        if found:
            d = found[0]["path"]
        else:
            print("No earlier session in this directory; starting a new one.", file=sys.stderr)
    console = Console(stderr=True, highlight=False)
    json_out = sys.stdout if as_json else None
    if d is not None and fork:                       # --fork: go on in a copy; the session picked stays as it was
        before = d.name
        d = session.fork(d)
        print(f"Forked {before} into {d.name}.", file=sys.stderr)
    if d is not None:
        bound = [k for k in ("provider", "api_base", "api_key_env") if k in overrides]
        if bound:                                    # a session keeps the API it was started with
            flags = ", ".join("--" + k.replace("_", "-") for k in bound)
            print(f"Ignored for a resumed session: {flags}.", file=sys.stderr)
        rc, summary = ui.run_headless(d, console=console, json_out=json_out, message=task.strip(),
                                      overrides={k: v for k, v in overrides.items() if k not in bound})
    else:
        trusted = session.trust(cwd) is True
        if not trusted and (session.project_files(cwd, remote=probe)
                            or session.skills(cwd, remote=probe)
                            != session.skills(cwd, project=False, remote=probe)):
            # Nobody is asked here, so without this line the project's instructions would just quietly be missing.
            print(UNTRUSTED_HEADLESS, file=sys.stderr)
        d = session.create(cwd, interactive=False, overrides=overrides, remote=probe)
        agent = runtime.Agent(d)
        agent.load_config()
        problem = session.credentials_problem(agent.cfg)
        if problem:                                  # before any request: the service would only answer 401
            from umivo.runtime import calltrace
            shutil.rmtree(d, ignore_errors=True)
            shutil.rmtree(calltrace.trace_dir(d), ignore_errors=True)
            return startup_error(problem)
        # a slash command that is a message (yours, a trusted project's, a skill, /init, /review) is sent as the
        # text it stands for, as the terminal sends it
        task = usercommands.expand(cwd, task.strip(), project=trusted, taken=ui.COMMANDS) or task.strip()
        ctx_prefix = session.context_block(cwd, project=trusted, remote=probe)
        (d / "task.md").write_text(ctx_prefix + task + "\n", encoding="utf-8")
        rc, summary = ui.run_headless(d, console=console, json_out=json_out, context_prefix_len=len(ctx_prefix))
    if summary:
        # the answer is what stdout is for: `x=$(umivo -p ...)` must not take an error for one
        print(summary, file=sys.stdout if rc == 0 else sys.stderr)
    return rc


VALUE_OPTIONS = {"-p", "--print", "--model", "--effort", "--provider", "--api-base", "--api-key-env",
                 "--sandbox", "--sandbox-network", "--ssh"}


def first_message(argv: list[str], commands: set[str]) -> tuple[list[str], str | None]:
    """`umivo "fix the failing test"`: a first word that is not a subcommand is treated as the session's first
    message. Returns the arguments without it, and the message."""
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            return argv, None
        if arg.startswith("-"):
            i += 2 if arg in VALUE_OPTIONS else 1
            if arg == "--resume" and i < len(argv) and not argv[i].startswith("-") and argv[i] not in commands:
                i += 1                                  # its optional session ID
            continue
        if arg in commands:
            return argv, None
        return argv[:i] + argv[i + 1:], arg
    return argv, None


def parse(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """`mcp add NAME -- COMMAND ...`: before Python 3.12 argparse rejects what follows `--` once options came before
    it, so the server's command is taken off first and handed over as it is."""
    cut = argv.index("--") if "--" in argv else -1
    if cut > 0 and "mcp" in argv[:cut]:
        args = parser.parse_args(argv[:cut])
        if getattr(args, "action", None) == "add":
            args.argv = argv[cut + 1:]
            return args
    return parser.parse_args(argv)


def pick_session(cwd: Path, wanted: str | None, latest: bool) -> Path | None:
    from umivo import session
    if wanted:
        root = session.sessions_dir()
        matches = sorted(d for d in root.iterdir() if d.is_dir() and d.name.startswith(wanted)) if root.is_dir() else []
        if len(matches) != 1:
            print(f"No single session matches {wanted!r}." if not matches else f"{wanted!r} is ambiguous.", file=sys.stderr)
            return None
        return matches[0]
    found = session.for_cwd(cwd)
    if not found:
        print("No earlier session in this directory; starting a new one.", file=sys.stderr)
        return None
    if latest:
        return found[0]["path"]
    from umivo import style, tui, ui
    palette = style.PALETTES[style.detect(session.load_settings().get("theme"))]
    pick = tui.select("Resume a session", ui.session_rows(found), style=style.pt_style(palette),
                      subtitle="Esc starts a new session")
    return found[pick]["path"] if pick is not None else None


def run_interactive(cwd: Path, args: argparse.Namespace, overrides: dict[str, Any],
                    probe: dict[str, Any] | None = None) -> int:
    if not sys.stdin.isatty():
        print("The interactive session needs a terminal; use `umivo -p \"<task>\"` for scripts.", file=sys.stderr)
        return 2
    from umivo import session, ui
    d = pick_session(cwd, args.resume or None, args.cont) if (args.cont or args.resume is not None) else None
    resumed = d is not None
    if d is not None and getattr(args, "fork", False):   # --fork: go on in a copy; the session picked stays as it was
        before = d.name
        d = session.fork(d)
        print(f"Forked {before} into {d.name}.", file=sys.stderr)
    if d is None:
        if session.trust(cwd) is None and ask_trust(cwd) is None:
            return 0
        d = session.create(cwd, interactive=True, overrides=overrides, remote=probe)
    app = ui.Interactive(d, cwd, first=getattr(args, "first", None), overrides=overrides)
    if resumed:
        bound = [k for k in ("provider", "api_base", "api_key_env") if k in overrides]
        if bound:                                    # the transcript is in the session's provider format
            print(f"Ignored for a resumed session: {', '.join('--' + k.replace('_', '-') for k in bound)}.", file=sys.stderr)
        for key, value in overrides.items():         # model and effort apply to it, without becoming defaults
            if key not in bound:
                app.agent.cfg[key] = value
        if "sandbox" in overrides:
            app.attach_sandbox()
    return app.run()


def cmd_sessions(args: argparse.Namespace) -> int:
    from umivo import session
    if args.action in ("rm", "export"):
        d = session.find(args.id) if args.id else None
        if d is None:
            print(f"No single session matches {args.id!r} (see `umivo sessions`).", file=sys.stderr)
            return 1
        if args.action == "export":
            from umivo import export
            html = args.html or bool(args.output and args.output.lower().endswith((".html", ".htm")))
            text = export.export_html(d) if html else session.export_markdown(d)
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
                print(f"Exported to {args.output}")
            else:
                print(text)
            return 0
        try:
            if not args.yes and input(f"Delete session {d.name} ({session.info(d).get('title') or 'untitled'})? [y/N] "
                                     ).lower() != "y":
                return 1
        except EOFError:
            print("No answer; nothing was deleted (use -y).", file=sys.stderr)
            return 1
        import shutil
        from umivo.runtime import calltrace
        try:
            with session.locked(d):        # a turn running here elsewhere finishes first, instead of losing its files
                shutil.rmtree(d)
                shutil.rmtree(calltrace.trace_dir(d), ignore_errors=True)
        except RuntimeError as exc:
            print(exc, file=sys.stderr)
            return 1
        print(f"Deleted {d.name}")
        return 0
    rows = session.all_sessions()
    if not args.all:
        rows = [r for r in rows if r.get("cwd") == str(Path.cwd())]
    for r in rows[: args.limit]:
        m = r.get("meta") or {}
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["updated"]))
        where = f"  {r.get('cwd')}" if args.all else ""
        print(f"{r['id']}  {when}  {m.get('model_calls', 0):>4} calls  {m.get('input_tokens', 0) / 1e6:>6.2f}M in  "
              f"{(r.get('title') or '(untitled)')[:60]}{where}")
    if not rows:
        print("No sessions here yet." if not args.all else "No sessions yet.")
    return 0


def cmd_trace(args: argparse.Namespace) -> int:
    """What every model call of a session was sent and got back, from its log/trace (see runtime/calltrace.py)."""
    import json
    from umivo import session
    from umivo.runtime import calltrace
    if args.id:
        d = session.find(args.id)
    else:
        here = session.for_cwd(Path.cwd(), interactive_only=False)
        d = Path(here[0]["path"]) if here else None
    if d is None:
        print(f"No single session matches {args.id!r} (see `umivo sessions`)." if args.id
              else "No session here yet (pass a session ID).", file=sys.stderr)
        return 1
    r = calltrace.Reader(calltrace.trace_dir(d))
    if not r.requests:
        print(f"{d.name} has no call trace: sessions record one from this version of Umivo on.", file=sys.stderr)
        return 1
    if args.request is not None:
        if args.request not in r.requests:
            print(f"No request {args.request}; this session has 1 to {max(r.requests)}.", file=sys.stderr)
            return 1
        text = json.dumps(r.body(args.request), indent=1, ensure_ascii=False) + "\n"
        if args.output:
            Path(args.output).write_text(text, encoding="utf-8")
            print(f"Request {args.request} written to {args.output}"
                  + ("" if r.check(args.request) else " (it does NOT match the recorded hash)"))
        else:
            sys.stdout.write(text)
        return 0
    if args.verify:
        bad = [n for n in r.requests if not r.check(n)]
        print(f"{len(r.requests) - len(bad)} of {len(r.requests)} requests rebuild exactly as sent"
              + (f"; these do not: {', '.join(map(str, bad))}" if bad else ""))
        return 1 if bad else 0
    edits: dict[int, list[dict]] = {}
    for ev in r.edits:
        edits.setdefault(ev["turn"], []).append(ev)
    size = sum(f.stat().st_size for f in calltrace.trace_dir(d).iterdir()) / 1e6
    failed = sum(1 for rs in r.responses.values() for x in rs if not x.get("ok"))
    print(f"{d.name} · {len(r.requests)} requests ({failed} failed) · {sum(map(len, edits.values()))} context edits · "
          f"trace {size:.1f} MB")
    print(f"{'#':>4}  {'turn':>4}  {'items':>5}  {'new':>4}  outcome")

    def tokens(count: int | None) -> str:
        return f"{count:,}" if count is not None else "?"

    for n, rec in r.requests.items():
        for ev in edits.pop(rec["turn"] - 1, []):      # an edit recorded in turn t is first sent with turn t + 1
            print(f"      edit ({ev['when']}): {len(ev['removed'])} items removed, {len(ev['added'])} written, "
                  f"{len(ev['after'])} in the transcript after it")
        outs = r.responses.get(n) or [{}]
        o = outs[-1]
        u = o.get("usage") or {}
        if o.get("ok"):
            what = f"ok · {tokens(u.get('input_tokens'))} in, {tokens(u.get('output_tokens'))} out"
            if o.get("missing_done"):
                what += " · no [DONE]"
        else:
            what = f"failed: {o.get('status') or o.get('error_type') or 'no answer'}" if o else "no outcome (cut short)"
        print(f"{n:>4}  {rec['turn']:>4}  {rec['items']:>5}  {len(rec['add']):>4}  {what}")
    print("umivo trace ID --request N prints a request exactly as sent; --verify checks them all.")
    return 0


def cmd_skills(args: argparse.Namespace) -> int:
    """The skills a session started here would be told about, and where they are looked for."""
    from umivo import session
    cwd = Path.cwd()
    trusted = session.trust(cwd) is True
    found = session.skills(cwd, project=trusted)
    for s in found:
        print(f"{s['name']}  {s['description'][:100]}\n    {s['path']}")
    if not found:
        print("No skills. A skill is a directory with a SKILL.md that opens with `name:` and `description:`, in:")
        for d in session.skill_dirs(cwd, project=trusted):
            print(f"  {d}")
    if not trusted:
        print("This folder is not trusted, so its own skills are left out.")
    return 0


def _cmd_mcp_bridged(args: argparse.Namespace, endpoint: str, token: str) -> int:
    from umivo import mcp, sandbox
    action = args.action or "list"
    if action in ("add", "remove", "login", "logout", "_daemon"):
        print("MCP servers cannot be changed from inside a sandbox.", file=sys.stderr)
        return 2
    timeout = float(getattr(args, "timeout", 120.0) or 120.0)
    try:
        if action == "list":
            reply = sandbox.bridge_call(endpoint, token, {"op": "list"}, timeout=timeout)
            if reply.get("error"):
                print(str(reply["error"]), file=sys.stderr)
                return 1
            for name in reply.get("servers") or []:
                print(name)
            return 0
        if action == "call":
            text = sys.stdin.read() if args.arguments == "-" else args.arguments
            try:
                arguments = json.loads(text or "{}")
            except ValueError as exc:
                from umivo.runtime import osutil as _osutil
                hint = (f" On Windows PowerShell, pipe JSON on stdin instead: "
                        f"'{{\"key\":\"value\"}}' | umivo mcp call {args.server} {args.tool} -"
                        if _osutil.IS_WINDOWS and args.arguments != "-" else "")
                print(f"The arguments are not valid JSON ({exc}).{hint}", file=sys.stderr)
                return 2
            if not isinstance(arguments, dict):
                print("The arguments must be a JSON object, e.g. '{\"path\": \"README.md\"}'.", file=sys.stderr)
                return 2
            reply = sandbox.bridge_call(
                endpoint, token,
                {"op": "call", "server": args.server, "tool": args.tool, "arguments": arguments, "timeout": timeout},
                timeout=timeout,
            )
            if reply.get("error"):
                print(f"{args.server}: {reply['error']}", file=sys.stderr)
                return 2 if reply.get("code") == "not_found" else 1
            result = reply.get("result") or {}
            print(mcp.result_text(result))
            return 1 if result.get("isError") else 0
        reply = sandbox.bridge_call(
            endpoint, token, {"op": "tools", "server": args.server, "timeout": timeout}, timeout=timeout,
        )
        if reply.get("error"):
            print(f"{args.server}: {reply['error']}", file=sys.stderr)
            return 2 if reply.get("code") == "not_found" else 1
        tools = list(reply.get("tools") or [])
        if args.json:
            print(json.dumps(tools, ensure_ascii=False, indent=1))
        elif args.tool:
            tool = next((t for t in tools if t["name"] == args.tool), None)
            if tool is None:
                print(f"{args.server} has no tool {args.tool!r}; it has: {', '.join(t['name'] for t in tools)}.",
                      file=sys.stderr)
                return 1
            print(f"{tool['name']}\n{str(tool.get('description') or '').strip()}\n\nInput schema:\n"
                  + json.dumps(tool.get("inputSchema") or {}, ensure_ascii=False, indent=1))
        else:
            for t in tools:
                first = (str(t.get("description") or "").strip().splitlines() or [""])[0]
                print(f"{t['name']}  {first[:160]}")
            if not tools:
                print(f"{args.server} offers no tools.")
    except Exception as exc:  # noqa: BLE001
        print(f"{getattr(args, 'server', 'mcp')}: {exc}", file=sys.stderr)
        return 1
    return 0


def _mcp_check(known: dict[str, dict[str, Any]], names: list[str], timeout: float) -> int:
    """Reach each server as `umivo mcp tools` does and print one line for it; 1 if any did not answer."""
    from umivo import mcp
    missing = [n for n in names if n not in known]
    if missing:
        print(f"No MCP server is called {missing[0]!r}" + (f"; there are: {', '.join(known)}." if known else
              "; none is set up (`umivo mcp add`)."), file=sys.stderr)
        return 2
    names = names or list(known)
    if not names:
        print("No MCP servers. Add one with `umivo mcp add NAME -- COMMAND [ARGS...]` or "
              "`umivo mcp add NAME --url URL`.")
        return 0
    width = max(len(n) for n in names)
    failed = False
    for name in names:
        start = time.monotonic()
        try:
            with mcp.open_client(name, known[name], timeout=timeout, autologin=False, use_cache=False) as client:
                count = len(client.tools())
        # OSError too: a socket timeout from a persistent server's proxy should be its line, not a traceback.
        except (mcp.McpError, OSError) as exc:
            failed = True
            print(f"  ✗ {name:<{width}}  {str(exc) or type(exc).__name__}")
            continue
        print(f"  ✓ {name:<{width}}  {count} tool{'' if count == 1 else 's'}  {time.monotonic() - start:.1f} s")
    return 1 if failed else 0


def cmd_mcp(args: argparse.Namespace) -> int:
    """The person's MCP servers: list, add, remove; and what the model runs from bash: tools, call."""
    import re

    from umivo import mcp, mcp_oauth, sandbox, session
    if args.action == "code":
        from umivo import mcp_code
        try:
            script = sys.stdin.read(65537) if args.script == "-" else args.script
            print(json.dumps(mcp_code.run(script, args.timeout), ensure_ascii=False))
            return 0
        except (ValueError, RuntimeError, OSError) as exc:
            print(f"MCP code: {exc}", file=sys.stderr)
            return 1
    bridge = os.environ.get(sandbox.BRIDGE_ENV)
    if bridge:
        return _cmd_mcp_bridged(args, bridge, os.environ.get(sandbox.TOKEN_ENV, ""))
    settings = session.read_settings()
    raw = settings.get("mcp_servers") if isinstance(settings.get("mcp_servers"), dict) else {}
    known = mcp.servers(settings)
    action = args.action or "list"
    if action in ("list", "check", "tools", "call") and os.environ.get("UMIVO_SESSION"):
        from umivo import acp_mcp
        try:
            known = acp_mcp.servers(settings, Path(os.environ["UMIVO_SESSION"]))
        except mcp.McpError as exc:
            print(exc, file=sys.stderr)
            return 1
    if action == "list":
        for name, spec in known.items():
            tag = " (persistent)" if spec.get("persistent") else ""
            label = "ACP session server" if "_acp_socket" in spec else mcp.describe(spec)
            if spec.get("url") and mcp_oauth.entry(name, str(spec["url"])):
                tag += " (signed in)"
            print(f"{name}  {label}{tag}")
        if not known:
            print("No MCP servers. Add one with `umivo mcp add NAME -- COMMAND [ARGS...]` or "
                  "`umivo mcp add NAME --url URL`.")
        return 0
    if action == "add":
        pairs = {}
        for kind, items in (("env", args.env), ("headers", args.header)):
            bad = [i for i in items if "=" not in i]
            if bad:
                print(f"{bad[0]!r} is not NAME=VALUE.", file=sys.stderr)
                return 2
            pairs[kind] = dict(i.split("=", 1) for i in items)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", args.server):
            print("A server's name is letters, digits, `_`, `.` and `-`.", file=sys.stderr)
            return 2
        if bool(args.url) == bool(args.argv):
            print("Give either --url URL or, after `--`, the command that starts the server.", file=sys.stderr)
            return 2
        spec = ({"url": args.url, **({"headers": pairs["headers"]} if pairs["headers"] else {})} if args.url else
                {"command": args.argv[0], "args": args.argv[1:], **({"env": pairs["env"]} if pairs["env"] else {}),
                 **({"persistent": True} if getattr(args, "persistent", False) else {})})
        session.save_setting("mcp_servers", {**raw, args.server: spec})
        if "--persistent" in spec.get("args", []) and not spec.get("persistent"):
            print("Warning: --persistent after -- is passed to the server. Umivo will start a new process per call. "
                  f"To reuse it, run `umivo mcp add {args.server} --persistent -- COMMAND [ARGS...]`.", file=sys.stderr)
        print(f"Added {args.server}: {mcp.describe(spec)}\nNew sessions are told about it; "
              f"`umivo mcp tools {args.server}` checks that it answers.")
        return 0
    if action == "remove":
        if args.server not in raw:
            print(f"No MCP server is called {args.server!r}.", file=sys.stderr)
            return 1
        session.save_setting("mcp_servers", {k: v for k, v in raw.items() if k != args.server})
        mcp_oauth.forget(args.server)
        mcp.forget_http_cache(args.server)
        print(f"Removed {args.server}.")
        return 0
    if action == "logout":
        mcp.forget_http_cache(args.server)
        print(f"Signed out of {args.server}." if mcp_oauth.forget(args.server) else f"Not signed in to {args.server}.")
        return 0
    if action == "check":
        return _mcp_check(known, args.servers, args.timeout)
    spec = known.get(args.server)
    if spec is None:
        print(f"No MCP server is called {args.server!r}" + (f"; there are: {', '.join(known)}." if known else
              "; none is set up (`umivo mcp add`)."), file=sys.stderr)
        return 2
    if action == "_daemon":
        return mcp.serve_daemon(args.server, spec)
    if action == "login":
        if os.environ.get("UMIVO_WEB_CLOUD") == "1":
            print(f"{args.server}: browser loopback OAuth sign-in is not available in cloud web sessions; "
                  "use an Authorization header in Settings → MCP or sign in via Umivo Desktop.", file=sys.stderr)
            return 2
        if not spec.get("url") or "_acp_socket" in spec:
            print(f"{args.server} is not reached over HTTP, so there is nothing to sign in to.", file=sys.stderr)
            return 2
        if any(str(k).lower() == "authorization" for k in spec.get("headers") or {}):
            print(f"{args.server} has an Authorization header in config.json, which is used instead of a sign-in.",
                  file=sys.stderr)
            return 2
        try:
            mcp.forget_http_cache(args.server)
            done = mcp_oauth.login(args.server, spec, open_browser=not args.no_browser, port=args.port,
                                   timeout=args.timeout)
        except (mcp_oauth.OAuthError, mcp.McpError) as exc:
            print(f"{args.server}: {exc}", file=sys.stderr)
            return 1
        left = ("; it is renewed by itself" if done["refreshable"] else "; sign in again when it stops working")
        print(f"Signed in to {args.server}{left}.\n`umivo mcp tools {args.server}` checks that it answers.")
        return 0
    try:
        if action == "call":
            text = sys.stdin.read() if args.arguments == "-" else args.arguments
            try:
                arguments = json.loads(text or "{}")
            except ValueError as exc:
                from umivo.runtime import osutil as _osutil
                hint = (f" On Windows PowerShell, pipe JSON on stdin instead: "
                        f"'{{\"key\":\"value\"}}' | umivo mcp call {args.server} {args.tool} -"
                        if _osutil.IS_WINDOWS and args.arguments != "-" else "")
                print(f"The arguments are not valid JSON ({exc}).{hint}", file=sys.stderr)
                return 2
            if not isinstance(arguments, dict):
                print("The arguments must be a JSON object, e.g. '{\"path\": \"README.md\"}'.", file=sys.stderr)
                return 2
        # Specific schema lookups (`umivo mcp tools <server> <tool>`) use the 5m tools cache when the
        # requested tool is present; listing all tools (`umivo mcp tools <server>`) always fetches live
        # (reusing the cached HTTP Mcp-Session-Id) so revoked OAuth tokens and newly added tools surface.
        tools = None
        if action == "tools" and args.tool and not args.json:
            cached = mcp.cached_http_tools(args.server, spec)
            if cached is not None and any(t.get("name") == args.tool for t in cached):
                tools = cached
        if tools is None:
            with mcp.open_client(args.server, spec, timeout=args.timeout) as client:
                if action == "call":
                    result = client.call(args.tool, arguments)
                    print(mcp.result_text(result))
                    return 1 if result.get("isError") else 0
                tools = client.tools()
        if args.json:
            print(json.dumps(tools, ensure_ascii=False, indent=1))
        elif args.tool:
            tool = next((t for t in tools if t["name"] == args.tool), None)
            if tool is None:
                print(f"{args.server} has no tool {args.tool!r}; it has: {', '.join(t['name'] for t in tools)}.",
                      file=sys.stderr)
                return 1
            print(f"{tool['name']}\n{str(tool.get('description') or '').strip()}\n\nInput schema:\n"
                  + json.dumps(tool.get("inputSchema") or {}, ensure_ascii=False, indent=1))
        else:
            for t in tools:
                first = (str(t.get("description") or "").strip().splitlines() or [""])[0]
                print(f"{t['name']}  {first[:160]}")
            if not tools:
                print(f"{args.server} offers no tools.")
    except mcp.McpError as exc:
        print(f"{args.server}: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_acp(args: argparse.Namespace) -> int:
    from umivo import acp
    overrides = {k: v for k, v in (("model", args.session_model), ("reasoning_effort", args.session_effort),
                                  ("provider", args.provider), ("api_base", args.api_base),
                                  ("api_key_env", args.api_key_env)) if v}
    return acp.run(overrides)


def cmd_web(args: argparse.Namespace) -> int:
    """The interface in a browser window (or, with --json, for the desktop app that starts this)."""
    from umivo import daemon, server
    if args.daemon:
        return daemon.serve(Path.cwd())
    if args.background:
        try:
            print(json.dumps(daemon.ensure(Path.cwd())), flush=True)
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0
    try:
        httpd, hub = server.make_server(Path.cwd(), args.port)
    except OSError as exc:
        print(f"Could not listen on 127.0.0.1:{args.port} ({exc}).", file=sys.stderr)
        return 1
    url = server.address(httpd, hub)
    if args.json:                                    # one line for the program that started us
        print(json.dumps({"url": url, "version": __version__}), flush=True)
    else:
        print(f"Umivo {__version__} is at {url}\n"
              "It answers this machine only, and only someone with this address. Ctrl-C stops it.", flush=True)
        if not args.no_open:
            import webbrowser
            webbrowser.open(url)
    import signal
    import threading
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, lambda *_: threading.Thread(target=httpd.shutdown, daemon=True).start())
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for c in list(hub.controllers.values()):     # stop what is running so every transcript is left closed
            c.interrupt()
        for c in list(hub.controllers.values()):
            if c.worker:
                c.worker.join(15)
            c.close()
        httpd.server_close()
    return 0


def _dir_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024  # type: ignore[assignment]
    return f"{n} B"


def _proxy_display(value: str) -> str:
    """Remove user information from a proxy URL before it is shown in a support diagnostic."""
    import re
    scheme = re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", value)
    start = scheme.end() if scheme else 0
    # Up to the last "@", as urllib reads a proxy: a password may hold "#", "?", "/" or "@" without being encoded,
    # and such a setting works. Nothing is parsed, so a malformed value is shown rather than stopping the check.
    at = value.rfind("@")
    return f"{value[:start]}***{value[at:]}" if at >= start else value


def cmd_doctor(args: argparse.Namespace) -> int:
    """Offline environment and security self-check: zero API calls, zero cost."""
    import os as _os
    import stat

    from umivo import session
    ok = True

    def row(passed: bool | None, label: str, detail: str) -> None:
        nonlocal ok
        if passed is False:
            ok = False
        mark = "✓" if passed is True else "!" if passed is None else "✗"
        print(f"  {mark} {label:<16} {detail}")

    print(f"Umivo {__version__} doctor ({sys.platform}, Python {sys.version.split()[0]})")
    # 1. Git (needed for /undo snapshots and @file indexing)
    git_bin = shutil.which("git")
    if git_bin:
        ver = subprocess.run([git_bin, "--version"], capture_output=True, text=True, timeout=5,
                             env=shellenv.clean_bundle_env(dict(os.environ))).stdout.strip()
        row(True, "git", ver)
    else:
        row(None, "git", "not found (/undo snapshots disabled)")
    # 2. Shell
    shell_bin = osutil.find_shell() if osutil.IS_WINDOWS else (shutil.which("bash") or shutil.which("sh"))
    shell_ok = bool(shell_bin and (Path(shell_bin).is_file() or shutil.which(shell_bin)))
    row(shell_ok, "shell", shell_bin or "neither bash nor sh found on PATH")
    # 3. Credentials & private file permissions
    cfg = session.new_config(Path.cwd(), interactive=True)
    prob = session.credentials_problem(cfg)
    row(prob is None, "credentials",
        "configured" if prob is None else "not configured — run `umivo login` or set an API key")
    home = auth.home()
    for fname in ("auth.json", "web.json"):
        fp = home / fname
        if fp.exists():
            if osutil.IS_WINDOWS:
                row(None, fname, "Windows ACL not verified (ensure only your user account has access)")
            else:
                mode = stat.S_IMODE(fp.stat().st_mode)
                safe = (mode & 0o077) == 0
                row(safe, fname, f"mode {oct(mode)}" + ("" if safe else f" (too open; run `chmod 600 {fp}`)"))
    # 4. Proxy & tools
    proxies = [f"{k}={_proxy_display(_os.environ[k])}" for k in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY")
               if _os.environ.get(k)]
    row(True, "proxy", ", ".join(proxies) if proxies else "none")
    editor = _os.environ.get("VISUAL") or _os.environ.get("EDITOR") or "unset"
    clip = ("windows" if sys.platform == "win32" else "osascript" if sys.platform == "darwin"
            else shutil.which("wl-paste") or shutil.which("xclip") or "none")
    row(True, "tools", f"editor={editor}, clipboard={clip}, node={'yes' if shutil.which('node') else 'no'}")
    # 5. Sandbox readiness
    from umivo import sandbox as _sandbox
    sbx_ok, sbx_detail = _sandbox.doctor_status(session.load_settings().get("sandbox"))
    row(sbx_ok, "sandbox", sbx_detail)
    # 6. MCP servers, counted only: reaching one starts a command or makes a request, so it has its own command
    from umivo import mcp
    count = len(mcp.servers(session.read_settings()))
    row(True, "mcp", f"{count} server{'' if count == 1 else 's'} configured (`umivo mcp check` reaches them)"
        if count else "none configured")
    # 6. Disk usage under ~/.umivo
    sizes = {name: _dir_bytes(home / name) for name in ("sessions", "trace", "snapshots", "trash", "web.log")}
    total = sum(sizes.values())
    parts = ", ".join(f"{k} {_fmt_bytes(v)}" for k, v in sizes.items() if v)
    detail = f"{_fmt_bytes(total)} ({parts})" if parts else "0 B (empty)"
    row(None if total > 1_000_000_000 else True, "disk", detail + (" — run `umivo gc`" if total > 1e9 else ""))
    return 0 if ok else 1


def cmd_gc(args: argparse.Namespace) -> int:
    """Reclaim disk space under ~/.umivo (old trash, orphan traces, stale snapshots, rotated logs, old outputs)."""
    from umivo import session
    home = auth.home()
    cutoff = time.time() - max(0.0, float(args.days)) * 86400.0
    dry = bool(args.dry_run)
    freed = 0
    actions: list[str] = []

    def remove(path: Path, label: str) -> None:
        nonlocal freed
        size = _dir_bytes(path)
        freed += size
        actions.append(f"  {'would remove' if dry else 'removed'} {label} ({_fmt_bytes(size)})")
        if not dry:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)

    # 1. Trash entries older than --days
    trash = home / "trash"
    trashed_ids: set[str] = set()
    if trash.is_dir():
        for entry in sorted(trash.iterdir()):
            try:
                try:
                    trashed_at = (entry / session.TRASHED_AT).stat().st_mtime
                except (FileNotFoundError, NotADirectoryError):
                    trashed_at = entry.stat().st_mtime
                if trashed_at < cutoff:
                    remove(entry, f"trash/{entry.name}")
                else:
                    # A session in the trash can still be moved back, so its trace stays with it. A name clash in
                    # the trash adds "-<unix time>" to the session's name.
                    name = entry.name
                    trashed_ids.add(name)
                    head, _, tail = name.rpartition("-")
                    if head and tail.isdigit() and len(tail) == 10:
                        trashed_ids.add(head)
            except OSError:
                pass
    # 2. Orphaned traces (session deleted)
    sess_dir = session.sessions_dir()
    known_ids = {d.name for d in sess_dir.iterdir() if d.is_dir()} if sess_dir.is_dir() else set()
    known_ids |= trashed_ids
    trace_root = home / "trace"
    if trace_root.is_dir():
        for entry in sorted(trace_root.iterdir()):
            if entry.is_dir() and entry.name not in known_ids:
                remove(entry, f"trace/{entry.name} (orphaned)")
    # 3. Large tool outputs in sessions older than --days
    if sess_dir.is_dir():
        for entry in sorted(sess_dir.iterdir()):
            out_dir = entry / "log" / "outputs"
            if not out_dir.is_dir():
                continue
            try:
                mtime = (entry / ".state" / "meta.json").stat().st_mtime if (
                    entry / ".state" / "meta.json").exists() else entry.stat().st_mtime
            except OSError:
                continue
            if mtime < cutoff and any(out_dir.iterdir()):
                remove(out_dir, f"sessions/{entry.name}/log/outputs")
    # 4. Stale snapshot repos (workdir gone) + git gc --auto on active ones
    snaps = home / "snapshots"
    if snaps.is_dir():
        for repo in sorted(snaps.iterdir()):
            if not repo.is_dir():
                continue
            wf = repo / "workdir"
            if wf.is_file():
                target = Path(wf.read_text(encoding="utf-8", errors="replace").strip())
                # An unmounted drive looks like a deleted project, so the repo also has to be old.
                if not target.exists() and repo.stat().st_mtime < cutoff:
                    remove(repo, f"snapshots/{repo.name} (missing workdir)")
                    continue
            if not dry and shutil.which("git") and (repo / "HEAD").exists():
                subprocess.run(["git", f"--git-dir={repo}", "gc", "--auto", "--quiet"],
                               capture_output=True, timeout=60,
                               env=shellenv.clean_bundle_env(dict(os.environ)))
    # 5. Rotated web.log.*
    for old_log in sorted(home.glob("web.log.*")):
        remove(old_log, old_log.name)

    if actions:
        print("\n".join(actions))
        print(f"{'Would free' if dry else 'Freed'} {_fmt_bytes(freed)}.")
    else:
        print(f"Nothing to clean (threshold: {args.days:g} days).")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    from umivo import stats
    by = stats.collect(args.days)
    print(f"Token use in the last {args.days:g} days (Umivo sessions; Codex and Claude Code from their local logs)")
    for line in stats.report(by, args.by_model):
        print(line)
    if not by:
        print("Nothing recorded in this period.")
    return 0


def update_command(prefix: Path, package_file: Path) -> list[str] | None:
    """How to upgrade this installation, judged by what installed it; None for a source checkout."""
    if "site-packages" not in package_file.resolve().parts:
        return None
    if (prefix / "uv-receipt.toml").exists():
        return ["uv", "tool", "upgrade", DIST]
    if (prefix / "pipx_metadata.json").exists():
        return ["pipx", "upgrade", DIST]
    # pip keeps an installation from a Git URL whose version has not changed, which is most new commits
    return [sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall", SOURCE]


def cmd_update(args: argparse.Namespace) -> int:
    import umivo
    cmd = update_command(Path(sys.prefix), Path(umivo.__file__))
    if cmd is None:
        print(f"Umivo {__version__} runs from a source checkout at {Path(umivo.__file__).resolve().parents[2]}; "
              "update it with git pull.")
        return 0
    if not shutil.which(cmd[0]) and not Path(cmd[0]).is_absolute():
        print(f"Umivo was installed with {cmd[0]}, which is not on PATH. Run: {' '.join(cmd)}", file=sys.stderr)
        return 1
    print(f"Umivo {__version__}: {' '.join(cmd)}")
    return subprocess.call(cmd)


def _ssh_takes_location(argv: list[str]) -> list[str]:
    """`--ssh -bad:/x`: argparse reads -bad:/x as an option; a location after --ssh is its value, even when it
    starts with '-' (parse() then rejects it with its own message)."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--ssh" and i + 1 < len(argv) and argv[i + 1].startswith("-") and ":" in argv[i + 1]:
            out.append("--ssh=" + argv[i + 1])
            i += 2
        else:
            out.append(a)
            i += 1
    return out


def main(argv: list[str] | None = None) -> int:
    raw = _ssh_takes_location(sys.argv[1:] if argv is None else list(argv))
    osutil.enable_windows_console()
    parser = argparse.ArgumentParser(prog="umivo", description="An agent harness that leaves the decisions to the model. "
                                     "Run without a command for an interactive session in the current directory.")
    parser.add_argument("--version", action="version", version=f"umivo {__version__}")
    parser.add_argument("-p", "--print", dest="task", metavar="TASK", help="run TASK without the interactive UI; "
                        "activity goes to stderr, the final summary to stdout. `-p -` reads TASK from standard input")
    parser.add_argument("--json", action="store_true", help="with -p: print one JSON event per line on stdout "
                        "(text, tool_start, tool_end, context_edit, ..., then result)")
    parser.add_argument("-c", "--continue", dest="cont", action="store_true",
                        help="continue the most recent session in this directory (with -p: TASK is its next message)")
    parser.add_argument("--ssh", metavar="HOST:PATH", help="work in a folder on another machine over SSH; "
                        "HOST is an alias from ~/.ssh/config or user@host")
    parser.add_argument("--resume", nargs="?", const="", metavar="SESSION",
                        help="resume a session by ID (prefix), or pick one from this directory")
    parser.add_argument("--fork", "--fork-session", dest="fork", action="store_true",
                        help="with --resume or -c: go on in a copy of the session, leaving it as it was")
    parser.add_argument("--model", dest="session_model", help="model for this session")
    parser.add_argument("--effort", dest="session_effort", choices=modelmetadata.LEVELS,
                        help="reasoning effort for this session, among those the model takes (none: thinking off)")
    parser.add_argument("--provider", choices=list(providers.PROVIDERS),
                        help="the model API: OpenAI Responses (default; ChatGPT sign-in or OPENAI_API_KEY), Anthropic "
                             "(ANTHROPIC_API_KEY), Copilot (official SDK), or OpenAI-compatible Chat Completions "
                             "(--api-base)")
    parser.add_argument("--api-base", help="API base URL, e.g. https://openrouter.ai/api/v1 for --provider openai-chat")
    parser.add_argument("--api-key-env", help="environment variable that holds the API key")
    parser.add_argument("--sandbox", choices=["off", "read-only", "workspace"],
                        help="isolate bash commands (off: default, read-only: no workspace writes, "
                             "workspace: write only to workdir and transcript)")
    parser.add_argument("--sandbox-network", choices=["off", "allowlist", "full"],
                        help="network policy inside the sandbox (off: default, allowlist: host proxy allowlist, "
                             "full: host proxy blocking private/loopback addresses)")
    sub = parser.add_subparsers(dest="command")
    p = sub.add_parser("login", help="Continue with ChatGPT (your ChatGPT plan), or save an API key: "
                                     "`login openai`, `login anthropic`, or sign in with `login copilot`")
    p.add_argument("service", nargs="?", default="chatgpt", choices=["chatgpt", "copilot", *KEY_SERVICES,
                                                                     *GOOGLE_SERVICES],
                   help="chatgpt (the default) signs in through the browser; openai and anthropic ask for an API key; "
                        "vertex and vertex-claude use the Google Cloud sign-in")
    p.add_argument("--key-env", metavar="NAME", help="save a key under this variable's name instead, for a gateway "
                   'or another service that config.json names with "api_key_env"')
    p.add_argument("--default", action="store_true", help="make this the provider of new sessions")
    p.add_argument("--region", help="the region of a regional service (bedrock: default AWS_REGION or us-east-1)")
    p.add_argument("--resource", help="the resource name in an Azure service's address (azure, azure-claude)")
    p.add_argument("--deployment", help="the deployment name an Azure service calls the model by")
    p.add_argument("--project", help="the Google Cloud project of a Vertex AI service (default GOOGLE_CLOUD_PROJECT)")
    p.add_argument("--new-account", action="store_true", help="register another ChatGPT account")
    p.add_argument("--port", type=int, default=auth.DEFAULT_PORT, help="local callback port (default 1455)")
    p.add_argument("--no-browser", action="store_true", help="print the sign-in link instead of opening a browser")
    p.add_argument("--phone", metavar="PHONE", help="umivo: sign in by phone via Telegram bot @umivoai")
    p.add_argument("--api-key", action="store_true", help="umivo: paste an API key instead of browser/phone sign-in")
    p.add_argument("--allow-plaintext", action="store_true", help="copilot: agree, without being asked, that the "
                   "GitHub sign-in is kept in a file under Umivo's home instead of the system keychain")
    p.set_defaults(func=cmd_login)
    p = sub.add_parser("logout", help="revoke and remove the ChatGPT sign-in, or remove a saved API key")
    p.add_argument("service", nargs="?", default="chatgpt", choices=["chatgpt", "copilot", *KEY_SERVICES])
    p.add_argument("--key-env", metavar="NAME", help="remove the key saved under this variable's name")
    p.set_defaults(func=cmd_logout)
    sub.add_parser("status", help="show the sign-in and which API keys are there").set_defaults(func=cmd_status)
    p = sub.add_parser("models", help="list the models you can use, or sync pricing/context windows")
    p.add_argument("--provider", choices=list(providers.PROVIDERS),
                   help="default: the provider of new sessions")
    p.add_argument("--sync", action="store_true",
                   help="refresh models.json context windows and pricing from the model catalog (models.dev)")
    p.add_argument("--catalog-url", help="override the catalog JSON URL for --sync")
    p.set_defaults(func=cmd_models)
    p = sub.add_parser("sessions", help="list, export or delete sessions")
    p.add_argument("action", nargs="?", choices=["list", "export", "rm"], default="list")
    p.add_argument("id", nargs="?", help="session ID (a unique prefix is enough)")
    p.add_argument("--all", action="store_true", help="list sessions from every directory")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("-o", "--output", help="export: write to this file instead of stdout (.html for a web page)")
    p.add_argument("--html", action="store_true", help="export: a self-contained web page instead of Markdown")
    p.add_argument("-y", "--yes", action="store_true", help="rm: do not ask")
    p.set_defaults(func=cmd_sessions)
    p = sub.add_parser("trace", help="what each model call of a session was sent and got back")
    p.add_argument("id", nargs="?", help="session ID (a unique prefix; default: the latest session here)")
    p.add_argument("--request", type=int, help="print request N exactly as it was sent (JSON)")
    p.add_argument("--verify", action="store_true", help="rebuild every request and check it against its hash")
    p.add_argument("-o", "--output", help="--request: write to this file instead of stdout")
    p.set_defaults(func=cmd_trace)
    sub.add_parser("skills", help="list the skills a session here is told about").set_defaults(func=cmd_skills)
    p = sub.add_parser("mcp", help="MCP servers: list, add, remove, check; `tools` and `call` reach one from a command")
    p.set_defaults(func=cmd_mcp)
    m = p.add_subparsers(dest="action")
    m.add_parser("list", help="the servers in config.json")
    code = m.add_parser("code", help="run an async JS body with servers(), tools(), call() and return JSON")
    code.add_argument("script", nargs="?", default="-", help="JavaScript body or - for stdin")
    code.add_argument("--timeout", type=float, default=60, help="seconds (default 60, maximum 600)")
    a = m.add_parser("add", help="add a server: `add NAME -- COMMAND [ARGS...]` or `add NAME --url URL`")
    a.add_argument("server", metavar="NAME")
    a.add_argument("--url", help="a server reached over HTTP")
    a.add_argument("--header", action="append", default=[], metavar="NAME=VALUE",
                   help="a header for --url; ${VAR} is taken from the environment at each call")
    a.add_argument("--env", action="append", default=[], metavar="NAME=VALUE",
                   help="a variable for the server's process; ${VAR} is taken from the environment at each call")
    a.add_argument("--persistent", action="store_true",
                   help="reuse a stdio process across calls (idle timeout 5 min): add NAME --persistent -- COMMAND [ARGS...]")
    a.add_argument("argv", nargs="*", metavar="COMMAND", help="after `--`: the command that starts the server")
    m.add_parser("remove", help="remove a server").add_argument("server", metavar="NAME")
    lg = m.add_parser("login", help="sign in to a server that asks for OAuth; the token is kept and renewed")
    lg.add_argument("server", metavar="NAME")
    lg.add_argument("--no-browser", action="store_true", help="print the sign-in link instead of opening a browser")
    lg.add_argument("--port", type=int, default=0, help="local port for the browser to come back to (default: any)")
    lg.add_argument("--timeout", type=float, default=300.0, help="seconds to wait for the sign-in (default 300)")
    m.add_parser("logout", help="forget a server's sign-in").add_argument("server", metavar="NAME")
    k = m.add_parser("check", help="reach every server (or the ones named) and say which answer")
    k.add_argument("servers", nargs="*", metavar="NAME")
    k.add_argument("--timeout", type=float, default=30.0, help="seconds to wait for each server (default 30)")
    d_mcp = m.add_parser("_daemon", help=argparse.SUPPRESS)
    d_mcp.add_argument("server", metavar="NAME")
    t = m.add_parser("tools", help="a server's tools; with a tool's name, its description and input schema")
    t.add_argument("server", metavar="NAME")
    t.add_argument("tool", nargs="?")
    t.add_argument("--json", action="store_true", help="every tool with its schema, as JSON")
    c = m.add_parser("call",
                     help="call a tool: `call NAME TOOL '{\"key\": \"value\"}'` (`-` reads the JSON from stdin)")
    c.add_argument("server", metavar="NAME")
    c.add_argument("tool")
    c.add_argument("arguments", nargs="?", default="{}")
    for x in (t, c):
        x.add_argument("--timeout", type=float, default=120.0, help="seconds to wait for the server (default 120)")
    sub.add_parser("acp", help="ACP v1 agent over stdio for editors and other clients").set_defaults(func=cmd_acp)
    p = sub.add_parser("web", help="the interface in a browser window, served to this machine only")
    p.add_argument("--port", type=int, default=0, help="port on 127.0.0.1 (default: any free one)")
    p.add_argument("--no-open", action="store_true", help="print the address instead of opening a browser")
    p.add_argument("--background", action="store_true",
                   help="for the desktop app: use the server running in the background, or start one that outlives "
                        "the app, and print its address as one JSON line")
    p.add_argument("--daemon", action="store_true", help=argparse.SUPPRESS)   # the background server itself
    p.add_argument("--json", action="store_true", help="print the address as one JSON line and open nothing "
                   "(what the desktop app uses)")
    p.set_defaults(func=cmd_web)
    p = sub.add_parser("stats", help="token use: Umivo, and Codex and Claude Code from their local logs")
    p.add_argument("--days", type=float, default=7, help="period in days (default 7)")
    p.add_argument("--by-model", action="store_true", help="one row per tool and model")
    p.set_defaults(func=cmd_stats)
    sub.add_parser("doctor", help="offline environment and security self-check (no API calls)").set_defaults(
        func=cmd_doctor)
    p = sub.add_parser("gc", help="reclaim disk space under ~/.umivo (old trash, orphan traces, snapshots)")
    p.add_argument("--days", type=float, default=30,
                   help="clean trash and outputs older than this many days (default 30)")
    p.add_argument("--dry-run", action="store_true", help="show what would be removed without deleting anything")
    p.set_defaults(func=cmd_gc)
    sub.add_parser("update", help="upgrade Umivo with the tool that installed it (uv, pipx or pip)").set_defaults(
        func=cmd_update)
    p = sub.add_parser("check", help="live check of a provider or sign-in with a tiny agent run")
    p.add_argument("service", nargs="?", choices=[*KEY_SERVICES], help="service preset (e.g. gemini, deepseek)")
    p.add_argument("--provider", default=argparse.SUPPRESS, choices=list(providers.PROVIDERS))
    p.add_argument("--api-base", default=argparse.SUPPRESS, help="API base URL")
    p.add_argument("--api-key-env", default=argparse.SUPPRESS, help="environment variable holding the API key")
    p.add_argument("--model", help=f"model slug (default: preset model, or {CHECK_MODEL} on ChatGPT)")
    p.add_argument("--effort", dest="session_effort", default=argparse.SUPPRESS, choices=modelmetadata.LEVELS,
                   help="reasoning effort for the check")
    p.set_defaults(func=cmd_check)
    commands = set(sub.choices)
    rest, first = first_message(raw, commands)
    args = parse(parser, rest)
    args.first = first
    if first is not None and args.task is not None:
        parser.error(f"give the task once: after -p, or as {first!r} without -p")
    from umivo import sandbox, session, umivo_cloud
    try:
        # The browser's recovery panel must open even with a broken config; bridged MCP runs inside a sandbox where
        # ~/.umivo/config.json is intentionally unreadable.
        if args.command != "web" and not (args.command == "mcp" and os.environ.get(sandbox.BRIDGE_ENV)):
            session.read_settings()
    except session.SettingsError as exc:             # going on would mean the defaults, and writing over the file
        print(exc, file=sys.stderr)
        return 2
    if args.command in (None, "web") and not os.environ.get(sandbox.BRIDGE_ENV):
        try:
            umivo_cloud.migrate_saved_connection()
        except Exception:  # noqa: BLE001  -- never block startup on a best-effort config upgrade
            pass
    if args.command:
        return int(args.func(args))
    cwd = Path.cwd()
    remote_probe: dict[str, Any] | None = None
    if args.ssh:                                      # the probe fails before anything else happens
        try:
            loc = remote.parse(args.ssh)
            remote_probe = remotehost.probe(loc.host, loc.path)
            cwd = Path(remotehost.canonical(loc.host, remote_probe["path"]))
        except (ValueError, remote.RemoteError) as exc:
            print(exc, file=sys.stderr)
            return 2
    overrides = {k: v for k, v in (("model", args.session_model), ("reasoning_effort", args.session_effort),
                                    ("provider", args.provider), ("api_base", args.api_base),
                                    ("api_key_env", args.api_key_env)) if v}
    if args.sandbox is not None or args.sandbox_network is not None:
        base_sbx = sandbox.parse_config(session.load_settings().get("sandbox"))
        mode = args.sandbox if args.sandbox is not None else (
            base_sbx.mode if base_sbx.enabled() else "workspace"
        )
        overrides["sandbox"] = sandbox.merge_overrides(base_sbx, mode=mode, network=args.sandbox_network).to_dict()
    if args.provider == "openai-chat" and not (args.api_base and args.session_model):
        print("--provider openai-chat needs --api-base and --model (for example --api-base https://openrouter.ai/api/v1 "
              "--model <model id> --api-key-env OPENROUTER_API_KEY).", file=sys.stderr)
        return 2
    if args.session_effort and not (args.cont or args.resume is not None):
        probe = session.new_config(cwd, interactive=False,
                                   overrides={k: v for k, v in overrides.items() if k != "reasoning_effort"})
        if not _effort_allowed(probe, probe["model"], args.session_effort):
            return 2
    try:
        if args.task is not None:
            return run_print(args.task, cwd, overrides, args.json, cont=args.cont, resume=args.resume,
                             fork=getattr(args, "fork", False), probe=remote_probe)
        return run_interactive(cwd, args, overrides, probe=remote_probe)
    except sandbox.SandboxError as exc:
        print(f"Sandbox error: {exc}", file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
