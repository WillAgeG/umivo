"""Sessions on disk, user settings, and the context the first message carries (environment, AGENTS.md).

A session is a runtime directory under $UMIVO_HOME/sessions/<id>/ with the runtime's usual layout (prompt.md,
config.json, transcript.json, log/, .state/) plus session.json (cwd, created, mode).
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import platform
import re
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

from umivo import memory, modelmetadata
from umivo import remotehost as _remotehost
from umivo.runtime import auth, media, osutil, providers, shellenv
from umivo.runtime import remote as _remote
from umivo.runtime.agent import DEFAULT_CONFIG, base_model, strip_date_snapshot

PROMPT = Path(__file__).resolve().parent / "prompt.md"
DEFAULT_MODEL = "gpt-6.1-sol"
DEFAULT_MODELS = {providers.RESPONSES: DEFAULT_MODEL, providers.ANTHROPIC: "claude-opus-5-5", providers.CHAT: None,
                  providers.COPILOT: "auto"}
DEFAULT_CATALOG_URL = "https://models.dev/api.json"
TRASHED_AT = ".trashed-at"
USER_SETTINGS = ("model", "reasoning_effort", "api_base", "auth", "api_key_env", "bash_timeout_s", "request_extra",
                 "shell_environment_policy", "retry_budget_s", "request_max_retries", "stream_max_retries",
                 "connection_max_retries", "unbounded_connection_retries", "stream_idle_timeout_ms", "compaction",
                 "observation_masking", "progress_updates", "status_line", "doom_loop_threshold",
                 "tool_output_max_chars", "bash_output_filter", "post_edit_diagnostics", "parallel_tool_calls",
                 "max_cost_usd", "next_question", "sandbox", "safe_commands", "permission_mode", "plan_mode",
                 "send_reasoning", "image_max_bytes", "context_window", "max_output_tokens", "model_options",
                 "service_tier", "cache_ttl", "web_search", "web_search_api_base", "web_search_api_key_env",
                 "file_edit", "browser", "image_generation", "prompt_cache_key", "cache_instructions_in_input",
                 "project_cache_prefix",
                 *(key for key in DEFAULT_CONFIG if key.startswith("cache_keepalive_")))
RETRY_BUDGET_S = None
PROVIDER_SETTINGS = ("model", "api_base", "auth", "api_key_env", "request_extra", "context_window",
                     "max_output_tokens", "image_max_bytes", "model_options", "service_tier", "cache_ttl")
PROJECT_FILES = ("AGENTS.md", "CLAUDE.md")     # per directory, the first that exists
# Context windows reported by GET /v1/models on the ChatGPT plan, 2026-10-11; the cache in models.json is preferred.
# Built-in service presets for `umivo login <service>` (label, provider, api_key_env, api_base, default_model).
SERVICES: dict[str, dict[str, Any]] = {
    "umivo": {"label": "Umivo", "provider": providers.RESPONSES, "api_key_env": "UMIVO_API_KEY",
              "api_base": "https://umivo.pro/v1", "model": "deepseek-v4.1-flash-1214", "reasoning_effort": "none"},
    "openai": {"label": "OpenAI", "provider": providers.RESPONSES, "api_key_env": "OPENAI_API_KEY"},
    "anthropic": {"label": "Anthropic", "provider": providers.ANTHROPIC, "api_key_env": "ANTHROPIC_API_KEY"},
    "openrouter": {"label": "OpenRouter", "provider": providers.CHAT, "api_key_env": "OPENROUTER_API_KEY",
                   "api_base": "https://openrouter.ai/api/v1", "model": "anthropic/claude-opus-5.5"},
    "gemini": {"label": "Google Gemini", "provider": providers.CHAT, "api_key_env": "GEMINI_API_KEY",
               "api_base": "https://generativelanguage.googleapis.com/v1beta/openai",
               "model": "gemini-4-neon"},
    "deepseek": {"label": "DeepSeek", "provider": providers.CHAT, "api_key_env": "DEEPSEEK_API_KEY",
                 "api_base": "https://api.deepseek.com/v1", "model": "deepseek-v4-pro"},
    "kimi": {"label": "Moonshot Kimi", "provider": providers.CHAT, "api_key_env": "MOONSHOT_API_KEY",
             "api_base": "https://api.moonshot.ai/v1", "model": "kimi-k3.1-pro"},
    "kimi-cn": {"label": "Moonshot Kimi (CN)", "provider": providers.CHAT, "api_key_env": "MOONSHOT_API_KEY",
                "api_base": "https://api.moonshot.cn/v1", "model": "kimi-k3.1-pro"},
    "qwen": {"label": "Alibaba Qwen", "provider": providers.CHAT, "api_key_env": "DASHSCOPE_API_KEY",
             "api_base": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "model": "qwen3.8-max"},
    "qwen-cn": {"label": "Alibaba Qwen (CN)", "provider": providers.CHAT, "api_key_env": "DASHSCOPE_API_KEY",
                "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen3.8-max"},
    "zai": {"label": "Z.ai GLM", "provider": providers.CHAT, "api_key_env": "ZAI_API_KEY",
            "api_base": "https://api.z.ai/api/paas/v4", "model": "glm-5.3"},
    "zhipu": {"label": "Zhipu GLM (CN)", "provider": providers.CHAT, "api_key_env": "ZHIPU_API_KEY",
              "api_base": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-5.3"},
    "minimax": {"label": "MiniMax", "provider": providers.CHAT, "api_key_env": "MINIMAX_API_KEY",
                "api_base": "https://api.minimax.io/v1", "model": "MiniMax-M3"},
    "minimax-cn": {"label": "MiniMax (CN)", "provider": providers.CHAT, "api_key_env": "MINIMAX_API_KEY",
                   "api_base": "https://api.minimax.cn/v1", "model": "MiniMax-M3"},
    "xai": {"label": "xAI", "provider": providers.CHAT, "api_key_env": "XAI_API_KEY",
            "api_base": "https://api.x.ai/v1", "model": "grok-4.7"},
    "groq": {"label": "Groq", "provider": providers.CHAT, "api_key_env": "GROQ_API_KEY",
             "api_base": "https://api.groq.com/openai/v1", "model": "openai/gpt-oss-120b"},
    "mistral": {"label": "Mistral", "provider": providers.CHAT, "api_key_env": "MISTRAL_API_KEY",
                "api_base": "https://api.mistral.ai/v1", "model": "mistral-large-4"},
    # A Bedrock API key is sent as the Anthropic SDK's key or a bearer token; both routes have no GET /models, and
    # which models an account may call depends on the account and its region, so the model is only a starting point.
    "bedrock": {"label": "Amazon Bedrock", "provider": providers.ANTHROPIC, "api_key_env": "AWS_BEARER_TOKEN_BEDROCK",
                "api_base": "https://bedrock-runtime.{region}.amazonaws.com/anthropic", "region": "us-east-1",
                "model": "global.anthropic.claude-opus-5-5"},
    "bedrock-openai": {"label": "Bedrock (OpenAI API)", "provider": providers.CHAT,
                       "api_key_env": "AWS_BEARER_TOKEN_BEDROCK",
                       "api_base": "https://bedrock-runtime.{region}.amazonaws.com/openai/v1", "region": "us-east-1",
                       "model": "openai.gpt-oss-120b-1:0"},
    # Azure names a model by the deployment the person made of it, so the model is asked for ("deployment") and the
    # preset's is only the name offered first. Each key variable is the one its vendor's own SDK reads.
    "azure": {"label": "Azure OpenAI", "provider": providers.RESPONSES, "api_key_env": "AZURE_OPENAI_API_KEY",
              "api_base": "https://{resource}.openai.azure.com/openai/v1", "model": DEFAULT_MODEL, "deployment": True},
    "azure-claude": {"label": "Azure Foundry Claude", "provider": providers.ANTHROPIC,
                     "api_key_env": "ANTHROPIC_FOUNDRY_API_KEY",
                     "api_base": "https://{resource}.services.ai.azure.com/anthropic", "model": "claude-opus-5-5",
                     "deployment": True},
    # Vertex AI signs requests with the person's Google Cloud sign-in instead of a key (auth "google"), in their
    # project; the global location, which Google recommends for its newest models, so the project is all that is asked
    "vertex": {"label": "Google Vertex AI", "provider": providers.CHAT, "auth": "google",
               "api_base": "https://aiplatform.googleapis.com/v1/projects/{project}/locations/global/endpoints/openapi",
               "model": "google/gemini-4-neon"},
    "vertex-claude": {"label": "Vertex AI Claude", "provider": providers.ANTHROPIC, "auth": "google",
                      "api_base": "https://aiplatform.googleapis.com/v1/projects/{project}/locations/global",
                      "model": "claude-opus-5-5"},
}
# What a preset's address leaves open ("{region}"), filled in at sign-in: the pattern a value must match, so that no
# value can move the address to another host, and how one is described.
PLACES = {"region": (re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d{1,2}"), "a region name like us-east-1"),
          "resource": (re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?"), "a resource name like my-resource"),
          "project": (re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]"), "a Google Cloud project ID like my-project")}
# Context windows reported by GET /v1/models on the ChatGPT plan, 2026-10-11; the cache in models.json is preferred.
CONTEXT_WINDOWS = {"gpt-6.3-astra": 1000000, "gpt-6.2-astra": 1050000, "gpt-6.2-sol": 1050000, "gpt-6.1-terra": 1050000,
                   "gpt-6.1-sol": 500000, "gpt-6-astra": 272000, "gpt-6-sol": 272000, "gpt-6-luna": 272000,
                   "gpt-5.6-sol": 272000, "gpt-5.6-terra": 272000, "gpt-5.6-luna": 272000,
                   # Anthropic documented model context windows, 2026-11
                   "claude-fable-5-2": 1000000, "claude-fable-5-1": 1000000, "claude-fable-5": 1000000,
                   "claude-opus-5-5": 1000000,
                   "claude-opus-5": 1000000, "claude-opus-4-8": 1000000, "claude-opus-4-7": 1000000,
                   "claude-opus-4-6": 1000000, "claude-sonnet-4-6": 1000000, "claude-sonnet-5-5": 1000000,
                   "claude-sonnet-5": 1000000, "claude-haiku-5-5": 1000000, "claude-haiku-4-5": 200000,
                   "claude-sonnet-4-5": 200000, "claude-opus-4-5": 200000,
                   # Mainstream third-party models when GET /models omits a context window.
                   "gemini-4-neon": 1048576, "gemini-4-hydrogen": 1048576, "gemini-4-carbon": 1048576,
                   "gemini-4-argon": 1048576, "gemini-3.8-flash": 1048576, "gemini-3.1-pro-preview": 1048576,
                   "gemini-2.5-pro": 1048576, "gemini-2.5-flash": 1048576,
                   "deepseek-v4-pro": 1048576, "deepseek-v4.1-flash": 1048576, "deepseek-v4.1-flash-1214": 1048576,
                   "deepseek-flash-1214": 1048576, "deepseek-v4-flash": 1048576,
                   "deepseek-chat": 128000, "deepseek-reasoner": 128000,
                   "kimi-k3.1-pro": 1048576, "kimi-k3": 1048576, "kimi-k2.7-code": 262144, "kimi-k2.6": 262144,
                   "qwen4-max": 1000000, "qwen3.8-max": 1000000, "qwen3.8-flash": 1000000,
                   "glm-5.3": 1048576, "glm-5.3-flash": 1048576, "glm-5": 200000, "glm-4.7": 200000,
                   "MiniMax-M4": 1000000, "minimax-m4": 1000000,
                   "MiniMax-M3": 1000000, "MiniMax-M3.1-Flash": 1048576, "minimax-m3": 1000000,
                   "minimax-m3.1-flash": 1048576, "mistral-large-4": 1048576, "mistral-large-4-0": 1048576,
                   "devstral-2512": 262144, "gpt-oss-120b": 131072,
                   "grok-4.7": 500000, "grok-4.6": 500000, "grok-4.5": 500000, "grok-4": 256000}
MODELS_TTL_S = 24 * 3600


def sessions_dir() -> Path:
    return auth.home() / "sessions"


class SettingsError(ValueError):
    """config.json is there but cannot be used; the message says where and why."""


def settings_path() -> Path:
    return auth.home() / "config.json"


def read_settings() -> dict[str, Any]:
    """The person's settings; {} when there is no file. A file that is not a JSON object raises SettingsError, so
    that nothing goes on as if the settings were the defaults (and nothing writes over what is in the file)."""
    path = settings_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise SettingsError(f"{path} cannot be read ({exc}).") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SettingsError(f"{path} is not valid JSON (line {exc.lineno}, column {exc.colno}: {exc.msg}). Fix it, or "
                            "move the file away to start from the defaults.") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{path} must hold a JSON object ({{...}}), not {type(data).__name__}. Fix it, or move "
                            "the file away to start from the defaults.")
    from umivo.runtime.compaction import validate
    from umivo.sandbox import validate as validate_sandbox
    try:
        validate(data.get("compaction"))
        validate_sandbox(data.get("sandbox"))
        if "safe_commands" in data and type(data["safe_commands"]) is not bool:
            raise ValueError("safe_commands must be true or false")
        if "permission_mode" in data and data["permission_mode"] is not None:
            from umivo.runtime.permissions import validate_permission_mode
            validate_permission_mode(data["permission_mode"])
        if "plan_mode" in data and type(data["plan_mode"]) is not bool:
            raise ValueError("plan_mode must be true or false")
        for bkey in ("bash_output_filter", "post_edit_diagnostics", "observation_masking", "status_line",
                     "parallel_tool_calls", "unbounded_connection_retries"):
            if bkey in data and data[bkey] is not None and type(data[bkey]) is not bool:
                raise ValueError(f"{bkey} must be true or false")
        if "tool_output_max_chars" in data and data["tool_output_max_chars"] is not None:
            val = data["tool_output_max_chars"]
            if type(val) is not int or not (0 <= val <= 4_000_000):
                raise ValueError("tool_output_max_chars must be an integer between 0 and 4000000")
        for rkey in ("request_max_retries", "stream_max_retries", "connection_max_retries", "doom_loop_threshold"):
            if rkey in data and data[rkey] is not None:
                val = data[rkey]
                if type(val) is not int or not (0 <= val <= 100):
                    raise ValueError(f"{rkey} must be an integer between 0 and 100")
        if "max_cost_usd" in data and data["max_cost_usd"] is not None:
            val = data["max_cost_usd"]
            if type(val) not in (int, float) or val != val or abs(val) == float("inf") or val < 0:
                raise ValueError("max_cost_usd must be a non-negative number")
    except ValueError as exc:
        raise SettingsError(f"{path}: {exc}") from None
    per_model = data.get("model_options")
    if per_model is not None and not isinstance(per_model, dict):
        raise SettingsError(f"{path}: model_options must be a JSON object ({{...}}) of model IDs, not "
                            f"{type(per_model).__name__}. Fix it, or move the file away to start from the defaults.")
    for model, options in (per_model or {}).items():
        if not isinstance(options, dict):
            raise SettingsError(f"{path}: model_options[{model!r}] must be a JSON object ({{...}}), not "
                                f"{type(options).__name__}. Fix it, or move the file away to start from the defaults.")
    return data


def load_settings() -> dict[str, Any]:
    """The settings, or {} when the file cannot be used: the command line refuses to start with such a file
    (cli.main), so this only happens when it breaks while a session is open."""
    try:
        return read_settings()
    except SettingsError:
        return {}


def gateway() -> dict[str, Any] | None:
    """The "gateway" setting: one service that serves GPT through the Responses API and Claude through the Messages
    API with one key (such as LiteLLM), e.g. {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "..."}.
    With it, the model's name picks the API, for new sessions and for /model."""
    gw = load_settings().get("gateway")
    return gw if isinstance(gw, dict) and gw.get("api_base") else None


def gateway_route(model: str, gw: dict[str, Any]) -> dict[str, Any]:
    """Provider settings for *model* through the gateway: Claude models (a name containing "claude-") take the
    Messages API at the base without /v1 (the SDK adds it), or at gw["anthropic_api_base"]; Gemini models (a name
    containing "gemini-") Chat Completions at the base, since some gateways serve them only there; the rest the
    Responses API. gw["accounts"] (prefix -> account) goes along: the runtime pins those models to that account."""
    base = str(gw["api_base"]).rstrip("/")
    route = {"api_key_env": gw.get("api_key_env"), "auth": "api_key", "accounts": gw.get("accounts")}
    if "claude-" in model:
        return {"provider": providers.ANTHROPIC, **route,
                "api_base": gw.get("anthropic_api_base") or (base[:-3] if base.endswith("/v1") else base)}
    if "gemini-" in model:
        return {"provider": providers.CHAT, "api_base": base, **route}
    return {"provider": providers.RESPONSES, "api_base": base, **route}


def umivo_route(model: str, cfg: dict[str, Any]) -> dict[str, Any] | None:
    """Route Claude models on Umivo Gateway natively to `/v1/messages` (`anthropic` provider with native
    `cache_control` breakpoints), and back to `/v1/responses` when switching from Claude to non-Claude."""
    from umivo import umivo_cloud as _umivo
    if not _umivo.is_umivo_config(cfg) or not model:
        return None
    raw_base = str(cfg.get("api_base") or _umivo.api_base()).strip().rstrip("/")
    root = raw_base[:-3] if raw_base.endswith("/v1") else raw_base
    low = model.strip().lower()
    slug = low.rsplit("/", 1)[-1]
    is_claude = slug.startswith("claude-") or "anthropic/claude-" in low
    auth_mode = str(cfg.get("auth") or "api_key")
    if is_claude:
        return {
            "provider": providers.ANTHROPIC,
            "api_base": root,
            "api_key_env": cfg.get("api_key_env") or _umivo.API_KEY_ENV,
            "auth": auth_mode,
        }
    if cfg.get("provider") == providers.ANTHROPIC:
        return {
            "provider": providers.RESPONSES,
            "api_base": f"{root}/v1",
            "api_key_env": cfg.get("api_key_env") or _umivo.API_KEY_ENV,
            "auth": auth_mode,
        }
    return None


@contextlib.contextmanager
def _settings_lock() -> Iterator[None]:
    """Serialize config.json / models.json read-modify-write across concurrent CLI and Web processes."""
    with osutil.file_lock(auth.home() / "config.lock", exclusive=True, blocking=True, dir_mode=0o777):
        yield


def _atomic_write_json(path: Path, data: Any) -> None:
    osutil.atomic_write_text(path, json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def write_settings(data: dict[str, Any]) -> None:
    """Through a temporary file, so that an interrupted write leaves the old settings."""
    _atomic_write_json(settings_path(), data)


CONNECTION_SETTINGS = ("provider", "gateway", "reasoning_effort", *PROVIDER_SETTINGS)


def sync_connection(data: dict[str, Any]) -> None:
    """Keep the active profile in step with older CLI and Advanced settings writers."""
    cid = data.get("active_connection")
    profiles = data.get("connections", {})
    if cid and isinstance(profiles, dict) and isinstance(profiles.get(cid), dict):
        profiles[cid]["config"] = {k: data[k] for k in CONNECTION_SETTINGS if k in data}


def model_efforts(config: dict[str, Any], model: str | None = None) -> list[str]:
    """The reasoning efforts to offer for *model* (default: the config's) at the config's service: those the service
    publishes, [] when it cannot be set, and every level but "none" when nothing is known (a gateway, say)."""
    name = str(model if model is not None else config.get("model") or "")
    cached = modelmetadata.clean_efforts(models_cache().get("efforts"))
    found = modelmetadata.efforts([cached, modelmetadata.bundled_efforts()], config.get("api_base"), name)
    return list(modelmetadata.DEFAULT_EFFORTS) if found is None else found


def fit_effort(effort: Any, efforts: list[str]) -> Any:
    """The offered level nearest to *effort*, a higher one on a tie; thinking is never turned off in its place."""
    if not efforts or effort in efforts:
        return effort
    levels = modelmetadata.LEVELS
    at = levels.index(effort) if effort in levels else levels.index(DEFAULT_CONFIG["reasoning_effort"])
    choices = [e for e in efforts if e != "none"] or efforts
    return min(choices, key=lambda e: (abs(levels.index(e) - at), -levels.index(e)))


def model_changes(config: dict[str, Any], model: str) -> dict[str, Any]:
    """Only explicitly configured per-model options override connection defaults. An effort the model does not take
    becomes the nearest one it does."""
    options = config.get("model_options") or {}
    if not options:
        window = (config.get("model_defaults") or {}).get("context_window")
        changed: dict[str, Any] = {"context_window": window or context_window(model)}
    else:
        defaults = config.get("model_defaults") or {}
        changed = {k: defaults.get(k) for k in ("context_window", "max_output_tokens", "image_max_bytes",
                                                "request_extra", "service_tier")}
        changed["reasoning_effort"] = defaults.get("reasoning_effort", DEFAULT_CONFIG["reasoning_effort"])
        changed.update({k: v for k, v in (options.get(model) or {}).items() if v is not None})
        changed.pop("tool_profile", None)  # Ignore saved options from older clients.
        if not changed.get("context_window"):
            changed["context_window"] = context_window(model)
    effort = changed.get("reasoning_effort", config.get("reasoning_effort"))
    fitted = fit_effort(effort, model_efforts({**config, **changed}, model))
    if fitted != effort:
        changed["reasoning_effort"] = fitted
    return changed


def save_setting(key: str, value: Any) -> None:
    """Set one key. Raises SettingsError rather than replace a file it could not read."""
    with _settings_lock():
        data = read_settings()
        data[key] = value
        sync_connection(data)
        write_settings(data)


def remove_setting(key: str) -> None:
    """Clear one key without losing settings saved concurrently by another process."""
    with _settings_lock():
        data = read_settings()
        data.pop(key, None)
        write_settings(data)


def save_session_setting(config: dict[str, Any], key: str, value: Any) -> None:
    """A model selected in an older connection must not overwrite a different new-session default."""
    with _settings_lock():
        data = read_settings()
        if data.get("active_connection") and config.get("connection_id") != data["active_connection"]:
            return
        if config.get("gateway") != data.get("gateway"):
            return
        if not config.get("gateway"):
            from umivo.connections import identity
            if identity(config) != identity(data):
                return
        data[key] = value
        sync_connection(data)
        write_settings(data)


def service_places(service: str) -> dict[str, str]:
    """What *service*'s address leaves open, each with the value offered first: a region or a project from the
    setting the vendor's own tools read, else the preset's; nothing for a resource, whose name only the person
    knows."""
    preset = SERVICES.get(service) or {}
    places = {}
    for place in re.findall(r"\{(\w+)\}", str(preset.get("api_base") or "")):
        names = {"region": ("AWS_REGION", "AWS_DEFAULT_REGION"),
                 "project": ("GOOGLE_CLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT", "GCLOUD_PROJECT")}.get(place, ())
        value = next((os.environ[name].strip() for name in names
                      if PLACES[place][0].fullmatch(os.environ.get(name, "").strip())), "")
        places[place] = value or str(preset.get(place) or "")
    return places


def place_problem(place: str, value: str) -> str | None:
    """What is wrong with *value* for an address's *place*, in words for the person; None when nothing is."""
    pattern, what = PLACES[place]
    if not value:
        return f"Enter {what}."
    return None if pattern.fullmatch(value) else f"{value!r} is not {what}."


def service_settings(service: str, places: dict[str, str] | None = None, model: str | None = None) -> dict[str, Any]:
    """What a key service sets besides its provider: its address (with *places* filled in), the variable its key is
    saved under and its model (*model*, an Azure deployment's name, else the preset's). Nothing for the two whose
    provider is the service. ValueError when a place is missing or malformed."""
    preset = SERVICES.get(service) or {}
    if not preset.get("api_base"):
        return {}
    base = str(preset["api_base"])
    for place, offered in service_places(service).items():
        value = str((places or {}).get(place) or offered).strip()
        problem = place_problem(place, value)
        if problem:
            raise ValueError(problem)
        base = base.replace("{" + place + "}", value)
    return {"api_base": base, **{k: preset[k] for k in ("api_key_env", "model", "auth") if k in preset},
            **({"model": model} if model else {})}


def service_of(provider: str, api_base: str) -> str | None:
    """The preset an address belongs to, in whichever region it names; None for an address of the person's own."""
    base = str(api_base or "").rstrip("/")
    for name, spec in SERVICES.items():
        own = str(spec.get("api_base") or providers.get(spec["provider"]).api_base).rstrip("/")
        pattern = re.escape(own)
        for place, (allowed, _) in PLACES.items():
            pattern = pattern.replace(re.escape("{" + place + "}"), allowed.pattern)
        prov_match = spec["provider"] == provider or (
            name == "umivo" and provider in (providers.RESPONSES, providers.CHAT)
        )
        if prov_match and re.fullmatch(pattern, base):
            return name
    return None


def set_default_provider(name: str, extra: dict[str, Any] | None = None) -> list[str]:
    """Make *name* the provider of new sessions (with optional preset keys like api_base / api_key_env / model).
    Prior connections are retained as profiles; removed active keys are returned for the CLI notice."""
    from umivo import connections
    with _settings_lock():
        data = read_settings()
        updated, dropped = connections.switch_provider(data, name, extra or {})
        write_settings(updated)
        return dropped


def credentials_problem(cfg: dict[str, Any]) -> str | None:
    """Why a session with this config has nothing to sign its requests with, in words for the person. None when it
    has, and for any service but the two public ones: a gateway or a local server may need no key at all."""
    name = str(cfg.get("provider") or providers.RESPONSES)
    prov = providers.get(name)
    if name == providers.COPILOT:
        from umivo.runtime import copilot
        if not copilot.available():
            return copilot.INSTALL
        return None if copilot.ready() else "Not signed in with GitHub Copilot. Run `umivo login copilot`."
    mode = str(cfg.get("auth") or "auto")
    env = str(providers.key_env(cfg, prov) or "")
    if mode == "google":
        return auth.google_problem()
    if mode == "none" or name == providers.CHAT:
        return None
    if str(cfg.get("api_base") or prov.api_base).rstrip("/") != prov.api_base.rstrip("/"):
        return None
    if name == providers.RESPONSES and mode in ("auto", "chatgpt") and auth.Store().has_login():
        return None                         # (only OpenAI's own address gets the sign-in: agent.plan_signs)
    if mode in ("auto", "api_key") and providers.api_key(env):
        return None
    if name == providers.ANTHROPIC:
        return (f"No Anthropic API key. Save one with `umivo login anthropic`, or set {env}.\n"
                "(Claude subscriptions cannot be used; Claude models need an API key.)")
    if mode == "chatgpt":
        return "Not signed in with ChatGPT. Run `umivo login`."
    return ("Not signed in. One of these sets Umivo up:\n"
            "  umivo login             sign in with ChatGPT (uses your Plus or Pro plan)\n"
            f"  umivo login openai      save an OpenAI API key (or set {env})\n"
            "  umivo login anthropic   save an Anthropic API key and use Claude models")


def models_cache() -> dict[str, Any]:
    try:
        data = json.loads((auth.home() / "models.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def refresh_models(token: str, api_base: str, provider: str = providers.RESPONSES,
                   timeout: float = 60) -> list[dict[str, Any]]:
    """Fetch the model list with its metadata (context windows) and cache it in $UMIVO_HOME/models.json."""
    if provider == providers.ANTHROPIC:
        with providers.anthropic_client(token, api_base, max_retries=0, timeout=timeout) as client:
            # One page is enough for discovery; iterating the SDK pager can issue unbounded requests.
            models = [{"slug": m.id, "display_name": m.display_name, "context_window": m.max_input_tokens,
                       "visibility": "list"} for m in client.models.list(limit=1000).data]
    else:
        data = auth.get_json(f"{api_base.rstrip('/')}/models", token, timeout=timeout)
        models = data.get("models") or [
            {"slug": m.get("id"), "display_name": m.get("name") or m.get("display_name"),
             "context_window": (m.get("context_window") or m.get("context_length") or m.get("max_model_len")
                                or m.get("input_token_limit") or (m.get("top_provider") or {}).get("context_length"))}
            for m in data.get("data") or [] if isinstance(m, dict)
        ]
    with _settings_lock():
        previous = models_cache()
        known = previous.get("models") or {}               # one cache for every provider: keep the others' entries
        for m in models:
            if not m.get("slug"):
                continue
            prev = known.get(m["slug"]) if isinstance(known.get(m["slug"]), dict) else {}
            merged = {**prev, **{k: m.get(k) for k in ("display_name", "context_window", "visibility",
                                                       "input_modalities") if m.get(k) is not None}}
            known[m["slug"]] = merged
        cache = {"fetched": time.time(), "models": known}
        if previous.get("efforts"):                  # synced from the catalog, which a service's list does not carry
            cache["efforts"] = previous["efforts"]
        _atomic_write_json(auth.home() / "models.json", cache)
    return models


def sync_catalog(url: str | None = None, timeout: float = 15.0) -> int:
    """Sync model context windows and per-token pricing from an external JSON catalog (default: models.dev/api.json)
    into models.json, including output limits and capabilities. Returns the number of updated model entries;
    returns 0 if catalog sync is disabled."""
    settings = load_settings()
    target = url if url is not None else settings.get("model_catalog_url", DEFAULT_CATALOG_URL)
    if not target:
        return 0
    raw = auth.get_json(str(target), timeout=timeout)
    if not isinstance(raw, dict):
        return 0
    updates: dict[str, dict[str, Any]] = modelmetadata.build(raw)
    efforts = modelmetadata.build_efforts(raw)
    for prov in raw.values():
        models = prov.get("models") if isinstance(prov, dict) else None
        if not isinstance(models, dict):
            continue
        for slug, info in models.items():
            if not isinstance(info, dict):
                continue
            entry: dict[str, Any] = {}
            if info.get("name"):
                entry["display_name"] = str(info["name"])
            cost = info.get("cost") if isinstance(info.get("cost"), dict) else None
            if cost and isinstance(cost.get("input"), (int, float)) and isinstance(cost.get("output"), (int, float)):
                inp = float(cost["input"]) / 1e6
                out = float(cost["output"]) / 1e6
                cr = float(cost.get("cache_read") if isinstance(cost.get("cache_read"), (int, float)) else 0.0) / 1e6
                cw_raw = cost.get("cache_write")
                cw = float(cw_raw) / 1e6 if isinstance(cw_raw, (int, float)) else inp
                entry["pricing"] = {"input": inp, "cached_input": cr, "cache_write": cw, "output": out}
            if entry:
                for key in dict.fromkeys((str(slug), str(slug).rsplit("/", 1)[-1])):
                    updates.setdefault(key, {}).update(entry)
    if not updates:
        return 0
    with _settings_lock():
        cache = models_cache()
        known = cache.get("models") if isinstance(cache.get("models"), dict) else {}
        for slug, entry in updates.items():
            prev = known.get(slug) if isinstance(known.get(slug), dict) else {}
            known[slug] = {**prev, **entry}
        _atomic_write_json(auth.home() / "models.json", {"fetched": time.time(), "catalog_synced": time.time(),
                                                          "models": known,
                                                          "efforts": efforts or cache.get("efforts") or {}})
    return len(updates)


def models_stale() -> bool:
    return time.time() - float(models_cache().get("fetched") or 0) > MODELS_TTL_S


def context_window(model: str, *, cache: dict[str, Any] | None = None) -> int | None:
    known = (models_cache().get("models") or {}) if cache is None else cache
    cached = modelmetadata.clean(known.get(model))
    bm = base_model(model)
    stripped = strip_date_snapshot(bm)
    return (cached.get("context_window") or CONTEXT_WINDOWS.get(model)
            or CONTEXT_WINDOWS.get(bm) or CONTEXT_WINDOWS.get(bm.lower())
            or modelmetadata.lookup(model).get("context_window") or modelmetadata.lookup(bm).get("context_window")
            or (CONTEXT_WINDOWS.get(stripped) or CONTEXT_WINDOWS.get(stripped.lower())
                or modelmetadata.lookup(stripped).get("context_window") if stripped != bm else None))


def model_metadata(model: str, *, cache: dict[str, Any] | None = None) -> dict[str, Any]:
    known = (models_cache().get("models") or {}) if cache is None else cache
    metadata = modelmetadata.lookup(model) or modelmetadata.lookup(base_model(model))
    metadata.update(modelmetadata.clean(known.get(model)))
    window = context_window(model, cache=known)
    if window:
        metadata["context_window"] = window
    return modelmetadata.clean(metadata)


def new_config(cwd: Path, *, interactive: bool, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """The config.json a session started in *cwd* now would get: the settings, the gateway's route, the overrides."""
    settings = load_settings()
    gw = settings.get("gateway")
    gw = gw if isinstance(gw, dict) and gw.get("api_base") else None
    if (overrides or {}).get("provider"):
        gw = None
    route = None
    if gw:
        model = str((overrides or {}).get("model") or settings.get("model") or DEFAULT_MODEL)
        route = {"model": model, **gateway_route(model, gw)}
    name = ((route or {}).get("provider") or (overrides or {}).get("provider")
            or settings.get("provider") or providers.RESPONSES)
    prov = providers.get(name)
    config: dict[str, Any] = {"provider": name, "model": DEFAULT_MODELS.get(name),
                              "reasoning_effort": DEFAULT_CONFIG["reasoning_effort"], "workdir": str(cwd),
                              "auth": "auto",
                              "api_key_env": None, "retry_budget_s": RETRY_BUDGET_S}
    if prov.api_base:
        config["api_base"] = prov.api_base
    same = bool(route) or (settings.get("provider") or providers.RESPONSES) == name
    config.update({k: v for k, v in settings.items() if k in USER_SETTINGS and (same or k not in PROVIDER_SETTINGS)})
    config.update(route or {})
    from umivo import umivo_cloud as _umivo
    if _umivo.is_umivo_config(config):
        if not (overrides or {}).get("model"):
            from umivo import ui as _ui
            cached = _ui.cached_models_reply(config)
            avail = _umivo.filter_chat_models(cached["models"]) if cached else []
            pref = cached.get("default_model") if cached else None
            if not avail:
                avail, prof_pref = _umivo.cached_catalog()
                pref = pref or prof_pref
            if pref and (not avail or any(m.lower() == pref.lower() for m in avail)):
                config["model"] = next((m for m in avail if m.lower() == pref.lower()), pref)
            elif avail:
                cur_m = str(config.get("model") or "").strip()
                if not cur_m or not any(m.lower() == cur_m.lower() for m in avail):
                    config["model"] = _umivo.pick_default_model(avail) or avail[0]
            elif not config.get("model"):
                config["model"] = _umivo.DEFAULT_MODEL
        if "reasoning_effort" not in settings and "reasoning_effort" not in (overrides or {}):
            config["reasoning_effort"] = _umivo.default_effort((overrides or {}).get("model") or config.get("model"))
    if interactive:
        config.update(max_turns=None, reasoning_summary="auto")   # no turn cap: the person can interrupt any time
        config.setdefault("progress_updates", False)
    config["gateway"] = gw
    config["connection_id"] = settings.get("active_connection") or "current"
    config["model_defaults"] = {k: (overrides or {}).get(k, config.get(k)) for k in
                                ("reasoning_effort", "context_window", "max_output_tokens", "image_max_bytes",
                                 "request_extra", "service_tier")}
    model = str((overrides or {}).get("model") or config.get("model") or "")
    config.update(model_changes(config, model))
    config.update(overrides or {})
    config.pop("tool_profile", None)
    if not gw and not (overrides or {}).get("provider"):
        u_route = umivo_route(model, config)
        if u_route and u_route["provider"] != config.get("provider"):
            config.update(u_route)
            config.update(model_changes(config, model))
            for k in ("reasoning_effort", "context_window", "max_output_tokens", "image_max_bytes",
                      "request_extra", "service_tier"):
                if overrides and k in overrides:
                    config[k] = overrides[k]
    config.setdefault("context_window", context_window(str(config["model"])) if config.get("model") else None)
    config["reasoning_effort"] = fit_effort(config.get("reasoning_effort"), model_efforts(config))
    # Last, once the address is settled: the provider's own key only goes to the provider's own address.
    config["api_key_env"] = providers.key_env(config, providers.get(config.get("provider")))
    return config


def reconcile_umivo_model(
    session_dir: Path,
    agent: Any,
    *,
    models: list[str] | None = None,
    default_model: str | None = None,
) -> bool:
    """If an existing Umivo session points to a removed/unavailable model (e.g. legacy `minimax-m4`),
    quietly switch it to the admin-configured default model while leaving still-available models untouched."""
    from umivo import ui as _ui, umivo_cloud as _umivo

    if not _umivo.is_umivo_config(getattr(agent, "cfg", None)):
        return False
    avail: list[str] = _umivo.filter_chat_models(models) if models is not None else []
    pref = default_model
    if not avail:
        cached = _ui.cached_models_reply(agent.cfg)
        if cached:
            avail = _umivo.filter_chat_models(cached.get("models"))
            pref = pref or cached.get("default_model")
    if not avail:
        avail, prof_pref = _umivo.cached_catalog()
        pref = pref or prof_pref
    if not avail:
        return False
    current = str(agent.cfg.get("model") or "").strip()
    if current and any(m.lower() == current.lower() for m in avail):
        return False
    target = _umivo.pick_default_model(avail, preferred=pref) or avail[0]
    if not target or target == current:
        return False
    changes: dict[str, Any] = {"model": target}
    gw = agent.cfg.get("gateway")
    route = gateway_route(target, gw) if gw else umivo_route(target, agent.cfg)
    api_switched = False
    if route and route.get("provider") != getattr(agent.provider, "name", None):
        try:
            agent.switch_api(target, **route)
        except Exception:  # noqa: BLE001
            return False
        changes.update(route)
        api_switched = True
    if not api_switched and hasattr(agent, "strip_stale_reasoning_for_model_switch"):
        try:
            agent.strip_stale_reasoning_for_model_switch(current, target)
        except Exception:  # noqa: BLE001
            pass
    changes.update(model_changes(agent.cfg, target))
    cfg_path = session_dir / "config.json"
    try:
        disk_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(disk_cfg, dict):
            disk_cfg = {}
    except (OSError, ValueError):
        disk_cfg = {}
    disk_cfg.update(changes)
    try:
        _atomic_write_json(cfg_path, disk_cfg)
    except OSError:
        pass
    agent.cfg.update(changes)
    if hasattr(agent, "note_config_saved"):
        agent.note_config_saved()
    try:
        agent.load_prompt()
    except Exception:  # noqa: BLE001
        pass
    agent.request_ends = []
    agent._last_prefix_fp = None
    agent.meta["last_cache_warm_at"] = 0.0
    try:
        agent.save_meta()
    except Exception:  # noqa: BLE001
        pass
    return True


def create(cwd: Path | None, *, interactive: bool, overrides: dict[str, Any] | None = None,
           project: bool = True, worktree: dict[str, Any] | None = None, web: bool = False,
           remote: dict[str, Any] | None = None) -> Path:
    sid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    d = sessions_dir() / sid
    d.mkdir(parents=True)
    if cwd is None:
        project = False
        remote = None                             # project=False sessions never come with remote
        # Outside the session: trashing its conversation must not remove files a branch still works on.
        cwd = (auth.home() / "workspaces" / sid).resolve()
        cwd.mkdir(parents=True)
    prompt = PROMPT.read_text(encoding="utf-8").replace("\r\n", "\n")
    (d / "prompt.md").write_bytes(prompt.encode("utf-8"))
    config = new_config(cwd, interactive=interactive, overrides=overrides)
    if remote:
        if not _remotehost.is_remote(cwd):              # a mixed state (local workdir + remote config) breaks bash
            raise ValueError(f"a remote session needs a remote location as its cwd, got {str(cwd)!r}")
        config["workdir"] = str(cwd)              # the canonical HOST:/path; the folder itself is on the remote
        config["remote"] = dict(remote)
    # Decided once, when the session starts: a folder the person has not said they trust keeps its AGENTS.md and
    # project skills out of the context, wherever the session was started from.
    # a worktree of a project (its own branch and folder) is trusted as the project's main folder is
    wt_project = str(worktree.get("project") or "") if isinstance(worktree, dict) else ""
    trusted_in = Path(wt_project) if wt_project else cwd
    config.setdefault("project_instructions", trust(trusted_in) is True if project else False)
    if not project:
        config.update(workdir=str(cwd), project_instructions=False)
    (d / "config.json").write_bytes((json.dumps(config, indent=1) + "\n").encode("utf-8"))
    info = {"id": sid, "cwd": str(cwd), "project": str(cwd) if project else None,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "interactive": interactive}
    if worktree and project:
        info.update(project=wt_project or str(cwd), worktree={k: str(worktree.get(k) or "")
                                                              for k in ("branch", "base")})
    (d / "session.json").write_bytes((json.dumps(info, indent=1) + "\n").encode("utf-8"))
    return d


def project_path(info: dict[str, Any]) -> str | None:
    """The selected folder, not the working directory; older sessions were always started in a project."""
    return info.get("project", info.get("cwd"))


def copy_path_fields(d: Path) -> dict[str, str]:
    """Shell-only sessions can exist before the first model turn writes a transcript.
    Hidden in multi-tenant cloud mode so container/server UMIVO_HOME paths are never exposed."""
    if os.environ.get("UMIVO_WEB_CLOUD") == "1":
        return {}
    directory = d.absolute()
    transcript = directory / "transcript.json"
    if transcript.is_file():
        return {"transcript_path": str(transcript)}
    return {"session_folder_path": str(directory)}


def info(d: Path, *, sidebar: bool = False) -> dict[str, Any]:
    try:
        data = json.loads((d / "session.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    data["turns"] = meta.get("turn", 0)
    data["updated"] = (d / ".state" / "meta.json").stat().st_mtime if meta else (d / "session.json").stat().st_mtime
    # when the person last sent a message: what lists are ordered by, so a session does not move while it works
    try:
        records = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        data["asked"] = float(records[-1]["time"]) if records else 0.0
        data["has_messages"] = bool(records)
    except (FileNotFoundError, ValueError, KeyError, TypeError, IndexError):
        data["asked"], data["has_messages"] = 0.0, False
    data["asked"] = data["asked"] or data["updated"]
    if sidebar:
        data["_derived_title"] = not data.get("title")
    data["title"] = data.get("title") or first_user_text(d)
    data["path"] = d
    if not sidebar:
        data["meta"] = meta
    return data


def _transcript_items(d: Path) -> list[dict[str, Any]]:
    """Read transcript.json whether wrapped in {"items": [...]} or edited as a bare list,
    falling back to .state/transcript.last_good.json when transcript.json is missing or corrupt."""
    for candidate in (d / "transcript.json", d / ".state" / "transcript.last_good.json"):
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError, OSError):
            continue
        items = data.get("items") if isinstance(data, dict) else data
        if isinstance(items, list):
            return [it for it in items if isinstance(it, dict)]
    return []


def first_user_text(d: Path) -> str:
    """The person's first words in the session, without the context block that precedes them."""
    from umivo import export
    for it in _transcript_items(d):
        if it.get("role") == "user":
            content = it.get("content") or []
            # Chat Completions keeps a message without images as a bare string, the other APIs as a list of parts
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "".join(c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str))
            else:
                text = ""
            text = export.user_text(text)
            return clip_title(text.splitlines()[0]) if text else ""
    return ""


def clip_title(line: str, limit: int = 80) -> str:
    """A first line too long to be a title, ended at a word with an ellipsis: cut mid-word, it reads as a fault."""
    if len(line) <= limit:
        return line
    cut = line[:limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:                            # text without spaces (Chinese, a path) is cut where it is
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def all_sessions() -> list[dict[str, Any]]:
    """Every session the person has sent a message in, or that has run a model call; the one they wrote to last
    first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [info(d) for d in root.iterdir() if d.is_dir() and (d / "session.json").exists()]
    return sorted((s for s in found if s.get("turns") or s.get("has_messages")), key=lambda s: s["asked"],
                  reverse=True)


def find(prefix: str) -> Path | None:
    root = sessions_dir()
    matches = [d for d in root.iterdir() if d.is_dir() and d.name.startswith(prefix)] if root.is_dir() else []
    return matches[0] if len(matches) == 1 else None


def _replace_output_prefixes(text: str, replacements: list[tuple[str, str]]) -> str:
    out = text
    for old_s, new_s in replacements:
        if old_s in out:
            out = out.replace(old_s, new_s)
    return out


def _rewrite_tool_output_value(value: Any, replacements: list[tuple[str, str]]) -> Any:
    if isinstance(value, str):
        return _replace_output_prefixes(value, replacements)
    if isinstance(value, list):
        return [_rewrite_tool_output_value(v, replacements) for v in value]
    if isinstance(value, dict):
        return {k: _rewrite_tool_output_value(v, replacements) for k, v in value.items()}
    return value


def _rewrite_tool_outputs(
    items: list[dict[str, Any]], replacements: list[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Rewrite spillover `log/outputs/` references only inside tool-output items, never user/assistant text."""
    if not replacements:
        return items
    rewritten: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            rewritten.append(item)
            continue
        if item.get("type") == "function_call_output" and "output" in item:
            rewritten.append({**item, "output": _rewrite_tool_output_value(item["output"], replacements)})
        elif item.get("role") == "tool" and "content" in item:
            rewritten.append({**item, "content": _rewrite_tool_output_value(item["content"], replacements)})
        elif item.get("role") == "user" and isinstance(item.get("content"), list):
            changed = False
            new_blocks: list[Any] = []
            for blk in item["content"]:
                if isinstance(blk, dict) and blk.get("type") == "tool_result" and "content" in blk:
                    new_val = _rewrite_tool_output_value(blk["content"], replacements)
                    if new_val != blk["content"]:
                        changed = True
                    new_blocks.append({**blk, "content": new_val})
                else:
                    new_blocks.append(blk)
            rewritten.append({**item, "content": new_blocks} if changed else item)
        else:
            rewritten.append(item)
    return rewritten


def _rewrite_journal_outputs(raw_journal: str, replacements: list[tuple[str, str]]) -> str:
    """Rewrite spillover `log/outputs/` path fields in tool journal entries without altering user messages."""
    if not replacements or not raw_journal:
        return raw_journal
    out_lines: list[str] = []
    for line in raw_journal.splitlines(keepends=True):
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
            continue
        try:
            rec = json.loads(stripped)
        except ValueError:
            out_lines.append(line)
            continue
        if not isinstance(rec, dict):
            out_lines.append(line)
            continue
        kind = rec.get("kind")
        changed = False
        if kind == "tool_call" and isinstance(rec.get("output"), str):
            new_out = _replace_output_prefixes(rec["output"], replacements)
            if new_out != rec["output"]:
                rec["output"] = new_out
                changed = True
        elif kind == "tool_result":
            for field in ("output", "path", "error"):
                if isinstance(rec.get(field), str):
                    new_val = _replace_output_prefixes(rec[field], replacements)
                    if new_val != rec[field]:
                        rec[field] = new_val
                        changed = True
        if changed:
            ending = "\n" if line.endswith("\n") else ""
            out_lines.append(json.dumps(rec, ensure_ascii=False) + ending)
        else:
            out_lines.append(line)
    return "".join(out_lines)


def fork(d: Path, items: list[dict[str, Any]] | None = None, messages: list[dict[str, Any]] | None = None,
         rewind_users: int | None = None) -> Path:
    """A new session in *d*'s folder holding its conversation: the transcript (or *items*, the part of it kept),
    the journal it is shown from (with a rewind of every message from number *rewind_users* on), the message
    records (or *messages*), the images, full tool outputs and the file snapshots; titled "… (branch)". *d* is
    left as it is, and so are the files in the folder: both sessions work on them. (/fork in the terminal,
    `--resume ID --fork`.)"""
    import shutil

    from umivo.runtime.agent import Agent
    if items is None:
        items = _transcript_items(d)
    src = info(d)
    src_cfg: dict[str, Any] = {}
    try:
        raw_cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
        if isinstance(raw_cfg, dict):
            src_cfg = raw_cfg
    except (FileNotFoundError, ValueError):
        pass
    src_project = project_path(src)
    src_wt = None
    if isinstance(src.get("worktree"), dict):
        src_wt = dict(src["worktree"])
        if src_project and not src_wt.get("project"):
            src_wt["project"] = src_project
    new = create(Path(src.get("cwd") or Path.cwd()), interactive=bool(src.get("interactive", True)),
                 project=src_project is not None, worktree=src_wt, remote=src_cfg.get("remote"))
    for name in ("config.json", "prompt.md"):
        if (d / name).exists():
            shutil.copy2(d / name, new / name)
    for name in ("images", "snapshots.git"):
        if (d / name).is_dir():
            shutil.copytree(d / name, new / name)
    (new / "log").mkdir(exist_ok=True)
    # Copy saved full tool outputs so the forked session never loses disk-backed spillover logs if the parent is trashed.
    output_replacements: list[tuple[str, str]] = []
    if (d / "log" / "outputs").is_dir():
        shutil.copytree(d / "log" / "outputs", new / "log" / "outputs", dirs_exist_ok=True)
        dst_native = str(new / "log" / "outputs")
        dst_posix = (new / "log" / "outputs").as_posix()
        seen_old: set[str] = set()
        for base in (d, d.resolve()):
            for old_s, new_s in (
                (str(base / "log" / "outputs") + os.sep, dst_native + os.sep),
                ((base / "log" / "outputs").as_posix() + "/", dst_posix + "/"),
            ):
                if old_s and old_s != new_s and old_s not in seen_old:
                    seen_old.add(old_s)
                    output_replacements.append((old_s, new_s))
        output_replacements.sort(key=lambda pair: len(pair[0]), reverse=True)
    if (d / "log" / "journal.jsonl").exists():
        if output_replacements:
            raw_journal = (d / "log" / "journal.jsonl").read_text(encoding="utf-8")
            (new / "log" / "journal.jsonl").write_text(
                _rewrite_journal_outputs(raw_journal, output_replacements), encoding="utf-8",
            )
        else:
            shutil.copy2(d / "log" / "journal.jsonl", new / "log" / "journal.jsonl")
    meta = {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        pass
    if rewind_users is not None:                    # what came after, taken back as a rewind takes it back
        with open(new / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": round(time.time(), 3), "turn": meta.get("turn", 0), "kind": "rewind",
                                "users": rewind_users}) + "\n")
    if messages is None:
        try:
            messages = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            messages = []
    if output_replacements:
        items = _rewrite_tool_outputs(items, output_replacements)
    _atomic_write_json(new / "messages.json", messages)
    if (d / "snapshots.json").exists():
        if rewind_users is not None:
            kept_commits = {m.get("commit") for m in messages if isinstance(m, dict) and m.get("commit")}
            try:
                raw_snaps = json.loads((d / "snapshots.json").read_text(encoding="utf-8"))
                filtered = [s for s in raw_snaps if isinstance(s, dict) and s.get("commit") in kept_commits] if isinstance(raw_snaps, list) else []
            except (OSError, ValueError):
                filtered = []
            _atomic_write_json(new / "snapshots.json", filtered)
        else:
            shutil.copy2(d / "snapshots.json", new / "snapshots.json")
    (new / ".state").mkdir(exist_ok=True)
    # Copy only videos referenced by the retained part of the chat. Audio is already inline.
    for key in media.video_ids(items):
        try:
            src_video = media.source(d, key)
        except ValueError:
            continue
        folder = new / ".state" / "media"
        folder.mkdir(exist_ok=True, mode=0o700)
        shutil.copyfile(src_video, folder / key)
    meta = {
        **meta,
        "session_id": uuid.uuid4().hex,
        "status": "idle",
        "finish_summary": None,
        "last_cache_warm_at": 0.0,
        "keepalive_pings": 0,
        "keepalive_cost_usd": 0.0,
        "keepalive_input_tokens": 0,
        "keepalive_cached_tokens": 0,
        "keepalive_output_tokens": 0,
        "keepalive_reported_input_tokens": 0,
        "keepalive_hits": 0,
        "keepalive_misses": 0,
        "keepalive_unreported": 0,
        "plan_mode_announced": Agent.plan_mode_announced_in(items),
    }
    meta.pop("pending_notes", None)
    meta.pop("idle_warming", None)
    meta.pop("keepalive_reported_input_unknown", None)
    meta.pop("compaction_pending", None)
    meta.pop("prefix_breaks", None)
    meta.pop("warm_cache_misses", None)
    meta.pop("cache_change_pending", None)
    meta.pop("last_output_tokens", None)
    meta.pop("turn_gaps_s", None)
    meta.pop("last_turn_end_at", None)
    if rewind_users is not None:
        meta.pop("request_ends", None)
    raw_ctx_item = meta.get("context_prefix_item")
    ctx_item = (
        raw_ctx_item if isinstance(raw_ctx_item, int) and not isinstance(raw_ctx_item, bool) and raw_ctx_item >= 0
        else 0
    )
    if not items or (meta.get("context_prefix_len") and ctx_item >= len(items)):
        meta.pop("context_prefix_len", None)
        meta.pop("context_prefix_item", None)
        if not items or rewind_users is not None:
            meta["context_injected"] = False
    _atomic_write_json(new / ".state" / "meta.json", meta)
    copy = Agent(new)                               # writes the transcript with its hash and last good copy
    try:
        copy.log_to_stderr = False
        copy.start()
        copy.items = list(items)
        copy.save_transcript()
        copy.save_meta()
    finally:
        copy.close()
    title = src.get("title") or "Untitled"
    set_title(new, title if title.endswith("(branch)") else f"{title} (branch)")
    return new


def schedule_remote_cleanup(d: Path) -> None:
    """Start the thread that removes a remote session's transcript mirror from the host, for every way a session
    is deleted: the CLI's trash() and the web's Hub.remove. One try, errors ignored, and never in this thread:
    an unreachable host must not freeze the request or the UI."""
    cfg: dict[str, Any] = {}
    try:
        cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return
    remote_cfg = cfg.get("remote") if isinstance(cfg, dict) else None
    if isinstance(remote_cfg, dict) and remote_cfg.get("host"):
        threading.Thread(target=_remote_mirror_cleanup, args=(remote_cfg, d.name), daemon=True).start()


@contextlib.contextmanager
def locked(d: Path) -> Iterator[None]:
    """Hold the session's own lock: a turn running in it elsewhere is refused, not written into.

    Taken even when no turn has made the lock file yet (a branch that never ran), and held until the caller
    finishes with the folder."""
    lock_path = osutil.session_lock_path(d)
    try:
        with osutil.file_lock(lock_path, exclusive=True, blocking=False, dir_mode=0o777):
            yield
    except BlockingIOError:
        raise RuntimeError("the model is working in that session in another Umivo; stop it there "
                           "first") from None


def trash(d: Path) -> Path:
    """Take a session out of every list by moving it to trash/ under Umivo's home (as the web's delete does):
    not deleted, so a mistake can be undone by moving it back. Refused while a turn runs in it elsewhere."""
    with locked(d):
        return _move_to_trash(d)


def _move_to_trash(d: Path) -> Path:
    import shutil
    target = auth.home() / "trash" / d.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target = target.with_name(f"{d.name}-{int(time.time())}")
    schedule_remote_cleanup(d)      # reads the config first: after the move the old path is gone
    # Write the timestamp before the session becomes visible to gc.
    (d / TRASHED_AT).touch()
    shutil.move(str(d), str(target))
    return target


def _remote_mirror_cleanup(info: dict[str, Any], sid: str) -> None:
    if not re.fullmatch(r"[0-9A-Za-z._-]+", sid):
        return
    try:
        _remote.run_fixed(info["host"], f"rm -rf \"$HOME\"/.cache/umivo/sessions/{sid}", timeout=10)
    except Exception:  # noqa: BLE001  (offline or gone: the mirror stays behind and is harmless)
        pass


def set_title(d: Path, title: str) -> None:
    path = d / "session.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["title"] = title
    _atomic_write_json(path, data)


TITLE_PROMPT = ("You name conversations. Given the start of one, reply with a title for it and nothing else: at most "
                "six words, in the language the person writes in, without quotes, Markdown or a full stop. Do not "
                "call a tool.")


TITLE_IDLE_SECONDS = 18.0


class IdleTitle:
    """One optional background title per open chat, after the turn queue drains."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._started = False
        self._deadline = 0.0

    @property
    def pending(self) -> bool:
        return self._timer is not None

    def touch(self) -> None:
        with self._lock:
            self._deadline = time.monotonic() + TITLE_IDLE_SECONDS

    def cancel(self) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None

    def schedule(self, callback: Callable[[], None]) -> None:
        with self._lock:
            if self._started or self._timer or not auto_titles():
                return
            self._deadline = time.monotonic() + TITLE_IDLE_SECONDS
            self._arm(callback, TITLE_IDLE_SECONDS)

    def _arm(self, callback: Callable[[], None], delay: float) -> None:
        def fire() -> None:
            with self._lock:
                if self._timer is not timer:
                    return
                remaining = self._deadline - time.monotonic()
                if remaining > 0:
                    self._arm(callback, remaining)
                    return
                self._started = True
            try:
                if auto_titles():
                    callback()
            finally:
                self.cancel()

        timer = threading.Timer(delay, fire)
        timer.name = "umivo-title"
        timer.daemon = True
        self._timer = timer
        try:
            timer.start()
        except RuntimeError:
            self._timer = None


def auto_titles() -> bool:
    return load_settings().get("session_titles", "auto") != "off"


def auto_title(d: Path) -> str | None:
    """Name a session after its first exchange, with one small call to its own model, and keep the name. Nothing is
    done when the person named it already, or when the call fails: the first line of their message stays the name.
    The model of the session never sees this call, and its tokens are not in the session's cost."""
    import tempfile

    from umivo import export
    from umivo.runtime.agent import Agent
    from umivo.runtime.compaction import SummaryRequest
    if json.loads((d / "session.json").read_text(encoding="utf-8")).get("title"):
        return None
    entries = list(export.timeline(d))
    asked = next((e["text"] for e in entries if e["kind"] == "user" and not e.get("queued")), "").strip()
    said = next((e["text"] for e in entries if e["kind"] == "assistant"), "").strip()
    if not asked:
        return None
    cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    offered_efforts = model_efforts(cfg)
    if "none" in offered_efforts:
        title_effort: Any = "none"
    elif "low" in offered_efforts:
        title_effort = "low"
    elif offered_efforts:
        title_effort = fit_effort("low", offered_efforts)
    else:
        title_effort = cfg.get("reasoning_effort")
    with tempfile.TemporaryDirectory(prefix="umivo-title-") as td:
        h = Path(td) / "title"
        h.mkdir()
        cfg.update({"workdir": td, "reasoning_effort": title_effort, "max_turns": 1, "status_line": False,
                    "progress_updates": False, "image_generation": False, "browser": False, "web_search": False,
                    "file_edit": False, "cache_instructions_in_input": False, "project_cache_prefix": False,
                    "cache_ttl": None, "prompt_cache_key": False, "request_extra": {}})
        (h / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        (h / "prompt.md").write_text(TITLE_PROMPT, encoding="utf-8")
        agent = Agent(h)
        agent.log_to_stderr = False
        try:
            agent.start()
            text = f"The person wrote:\n{asked[:2000]}" + (f"\n\nThe reply began:\n{said[:1000]}" if said else "")
            req = SummaryRequest(agent)
            req.tools = []
            req.prompt = TITLE_PROMPT
            req._disable_cache_control = True
            req.items = [agent.provider.user([{"type": "input_text", "text": text}])]
            agent._summary_request = req
            _, calls, reply = agent.provider.digest(agent.call_model(), False)
        except Exception:  # noqa: BLE001  -- a name is a nicety: any failure leaves the session as it was
            return None
        finally:
            agent._summary_request = None
            if hasattr(agent.provider, "close"):
                agent.provider.close()
    title = clean_title(reply)
    if not title or calls:
        return None
    try:
        sess_path = d / "session.json"
        if not sess_path.is_file() or json.loads(sess_path.read_text(encoding="utf-8")).get("title"):
            return None                               # vanished or named by the person meanwhile: theirs stays
        set_title(d, title)
    except (OSError, ValueError):
        return None
    return title


def clean_title(reply: str) -> str:
    line = next((x for x in (reply or "").strip().splitlines() if x.strip()), "")
    for _ in range(2):                                # **Title: "x"**: the wrapping, the label, the wrapping again
        line = line.strip().lstrip("#").strip().strip("*_`\"'“”‘’「」『』").strip()
        line = re.sub(r"^(title|标题)\s*[:：]\s*", "", line, flags=re.I)
    return line.rstrip(".。!！").strip()[:80]


def closed_fence(text: str) -> str:
    """*text* with the code block it leaves open closed: a reply stopped while it streamed one would otherwise take
    what follows it in the export into that block."""
    from markdown_it import MarkdownIt
    lines = text.count("\n") + 1
    # With a line after the text, a block the text leaves open runs on past its last line; one it closes, or one
    # its list item ends, does not.
    for t in MarkdownIt("commonmark").parse(f"{text}\nafter\n"):
        if t.type == "fence" and t.map and t.map[1] > lines:
            return f"{text}\n{t.markup}"
    return text


def export_markdown(d: Path, max_output_lines: int = 60) -> str:
    """The whole session as Markdown, from its journal: every message, command, output, patch and context edit,
    including what the model later removed from its own context."""
    s = info(d)
    meta = s.get("meta") or {}
    cfg: dict[str, Any] = {}
    try:
        cfg = json.loads((d / "config.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        pass
    out = [f"# {s.get('title') or d.name}", "",
           f"Umivo session `{d.name}` · {s.get('cwd')} · {cfg.get('provider', 'openai-responses')} "
           f"{cfg.get('model')} · started {s.get('created')}", ""]
    fence = "````"
    open_console = False
    from umivo import export
    known = export._known_calls(d)
    for ev in export.journal(d):
        kind = ev.get("kind")
        if open_console and kind in ("user", "assistant", "tool_call", "transcript_edit", "interrupt"):
            out += [fence, ""]
            open_console = False
        if kind == "user" and not ev.get("context_only"):
            text = export.user_text(str(ev.get("text", "")))
            out += ["## You" + (" (queued while the model worked)" if ev.get("queued") else ""), "",
                    closed_fence(text), ""]
        elif kind == "user":
            out += ["## You (shared)", "", f"{fence}text", str(ev.get("text", "")), fence, ""]
        elif kind == "assistant" and ev.get("text"):
            out += ["## Model", "", closed_fence(str(ev["text"])), ""]
        elif kind == "tool_call":
            args = export._args(str(ev.get("args") or ""), known)
            if ev.get("tool") == "bash":
                out += [f"{fence}console", f"$ {args.get('command', '')}"]
                open_console = True
            elif ev.get("tool") == "apply_patch":
                out += [f"{fence}diff", str(args.get("patch", "")).strip(), fence, ""]
            elif ev.get("tool") == "finish":
                out += [f"**Finished:** {args.get('summary', '')}", ""]
            else:
                out += [f"`{ev.get('tool')}` {json.dumps(args)}", ""]
        elif kind == "tool_result" and ev.get("tool") == "bash":
            if not open_console:
                out += [f"{fence}console"]
            text = ""
            try:
                text = Path(str(ev.get("output"))).read_text(encoding="utf-8", errors="replace").split("\n", 1)[-1]
            except (OSError, ValueError):
                pass
            body = text.rstrip("\n").splitlines()
            if len(body) > max_output_lines:
                body = body[: max_output_lines // 2] + [f"… {len(body) - max_output_lines} lines …"] + body[-max_output_lines // 2:]
            status = "killed (timeout)" if ev.get("killed") else f"exit {ev.get('exit_code')}"
            out += [*body, f"[{status}, {ev.get('duration_s')}s]", fence, ""]
            open_console = False
        elif kind == "transcript_edit" and ev.get("viewed"):
            from umivo.ui import viewed_note
            out += [f"> ◉ The model viewed {viewed_note(ev['viewed'])}", ""]
        elif kind == "transcript_edit":
            who = "You edited" if ev.get("when") == "between turns" else "The model edited"
            from umivo.ui import edit_note
            note = edit_note({**ev, "before": ev.get("items_before"), "after": ev.get("items_after")})
            out += [f"> ↺ {who} the context: {note}", ""]
        elif kind == "interrupt":
            out += ["> ⏹ interrupted", ""]
    if open_console:
        out += [fence, ""]
    m = meta
    if m:
        cached = 100 * m.get("cached_tokens", 0) / m["input_tokens"] if m.get("input_tokens") else 0
        out += ["---", "", f"{m.get('model_calls', 0)} model calls · {m.get('tool_calls', 0)} tool calls · input "
                f"{m.get('input_tokens', 0):,} tokens ({cached:.0f}% cached) · output {m.get('output_tokens', 0):,} · "
                + (f"${m.get('cost_usd', 0):.2f} at API prices" if m.get("cost_known", True) else "cost unknown"), ""]
    return "\n".join(out)


def for_cwd(cwd: Path, interactive_only: bool = True) -> list[dict[str, Any]]:
    """Sessions started in *cwd* (the interactive ones, unless told otherwise), most recently used first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [info(d) for d in root.iterdir() if d.is_dir()]
    want = str(cwd) if _remotehost.is_remote(cwd) else osutil.norm_path_key(cwd)
    def _matches_cwd(raw_cwd: Any) -> bool:
        if not raw_cwd:
            return False
        if _remotehost.is_remote(raw_cwd):
            return str(raw_cwd) == want
        return not _remotehost.is_remote(cwd) and osutil.norm_path_key(raw_cwd) == want
    return sorted((s for s in found if _matches_cwd(s.get("cwd"))
                   and (s.get("turns") or s.get("has_messages"))
                   and (s.get("interactive") or not interactive_only)), key=lambda s: s["asked"], reverse=True)


# ---- context for the first message ------------------------------------------------------------------------------- #
# Git run by Umivo itself in a folder nobody has looked at yet: a repository's own .git/config can name a command
# (core.fsmonitor) that `git ls-files` or `git status` would run, so opening a folder would run code from it.
GIT = ("git", "-c", "core.fsmonitor=false")

_remote_roots: dict[str, Path | None] = {}    # git root per HOST:PATH, for the process lifetime


def git_file_names(cwd: Path, *, timeout: int) -> list[str] | None:
    """The literal names for @ completion, or None when the caller should walk the directory."""
    try:
        out = subprocess.run([*GIT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             cwd=cwd, capture_output=True, timeout=timeout,
                             env=shellenv.clean_bundle_env(dict(os.environ)), **osutil.no_console_kwargs())
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode:
        return None
    # Text mode rewrites carriage returns. Decode each name separately so a non-UTF-8 entry neither
    # hides its neighbours nor suggests a different file whose name contains a replacement character.
    names: list[str] = []
    for raw in out.stdout.split(b"\0"):
        if raw:
            try:
                names.append(raw.decode("utf-8"))
            except UnicodeDecodeError:
                continue
    return names


_scoped_git_roots: contextvars.ContextVar[dict[Path, Path | None] | None] = contextvars.ContextVar(
    "_scoped_git_roots", default=None,
)


@contextlib.contextmanager
def reuse_git_root() -> Iterator[None]:
    """Reuse `git rev-parse --show-toplevel` results within a single operation (never cached permanently)."""
    existing = _scoped_git_roots.get()
    if existing is not None:
        yield
        return
    token = _scoped_git_roots.set({})
    try:
        yield
    finally:
        _scoped_git_roots.reset(token)


def git_root(cwd: Path) -> Path | None:
    if _remotehost.is_remote(cwd):
        return _remote_git_root(cwd)
    cache = _scoped_git_roots.get()
    key: Path | None = None
    if cache is not None:
        try:
            key = cwd.resolve()
        except OSError:
            key = None
        if key is not None and key in cache:
            return cache[key]
    try:
        out = subprocess.run([*GIT, "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=5,
                             env=shellenv.clean_bundle_env(dict(os.environ)), **osutil.no_console_kwargs())
    except (OSError, subprocess.SubprocessError):
        result: Path | None = None
    else:
        result = Path(out.stdout.strip()).resolve() if out.returncode == 0 and out.stdout.strip() else None
    if cache is not None and key is not None:
        cache[key] = result
    return result


def _remote_git_root(cwd: Path) -> Path | None:
    loc = _remote.parse(str(cwd))
    key = str(loc)
    if key in _remote_roots:
        return _remote_roots[key]
    info = _remotehost.known_host(loc.host)
    if info.get("path") == loc.path and info.get("root"):
        root = Path(f"{loc.host}:{info['root']}")     # the probe of this very folder already asked git
        _remote_roots[key] = root
        return root
    git = (info.get("git") or "git")
    root: Path | None = None
    try:
        out = _remotehost.run(loc.host, loc.path, [git, "-c", "core.fsmonitor=false", "rev-parse",
                                                   "--show-toplevel"], timeout=20)
        text = out.stdout.decode("utf-8", errors="replace").strip()
        if out.returncode == 0 and text.startswith("/"):
            root = Path(f"{loc.host}:{text}")
        _remote_roots[key] = root                    # a git that ran answers; a RemoteError or timeout is not
    except (OSError, subprocess.SubprocessError, _remote.RemoteError):
        pass                                         # a transient failure: the next caller asks again
    return root


def project_key(cwd: Path) -> str:
    """What a trust decision is recorded for: the repository a folder is in, or the folder itself."""
    if _remotehost.is_remote(cwd):
        loc = _remote.parse(str(cwd))
        root = _remote_git_root(cwd)
        return str(root) if root is not None else str(loc)
    return str(git_root(cwd.resolve()) or cwd.resolve())


def trust(cwd: Path) -> bool | None:
    """True or False once the person has said whether they trust this folder (`projects` in config.json), else None."""
    projects = load_settings().get("projects")
    key = project_key(cwd)
    level = projects.get(key) if isinstance(projects, dict) else None
    if level is None and osutil.IS_WINDOWS and isinstance(projects, dict):
        norm = os.path.normcase(key)
        level = next((v for k, v in projects.items() if isinstance(k, str) and os.path.normcase(k) == norm), None)
    # a value edited by hand into something else is asked about again, rather than stopping every session
    return {"trusted": True, "untrusted": False}.get(level) if isinstance(level, str) else None


def set_trust(cwd: Path, trusted: bool) -> None:
    with _settings_lock():
        data = read_settings()
        projects = dict(data["projects"]) if isinstance(data.get("projects"), dict) else {}
        projects[project_key(cwd)] = "trusted" if trusted else "untrusted"
        data["projects"] = projects
        write_settings(data)


def project_files(cwd: Path, remote: dict[str, Any] | None = None) -> list[Path]:
    """AGENTS.md (or CLAUDE.md) from the repository root down to cwd, outermost first. Remote is decided by the
    cwd alone: it never depends on a probe having run in this process."""
    if _remotehost.is_remote(cwd):
        return [Path(p) for p, _ in _remote_project_files(cwd)]
    cwd = cwd.resolve()
    root = git_root(cwd) or cwd
    dirs = [cwd] + [p for p in cwd.parents if root == p or root in p.parents]
    found = []
    for d in reversed(dirs):
        for name in PROJECT_FILES:
            if (d / name).is_file():
                found.append(d / name)
                break
    return found


def _dirs_to_root(path: str, root: str) -> list[str]:
    """*path* and its parents down to *root* (pure string paths: nothing touches a filesystem)."""
    p = Path(path)
    return [path] + [str(x) for x in p.parents if str(x) == root or str(x).startswith(root + "/")]


def _remote_project_files(cwd: Path) -> list[tuple[str, bytes]]:
    """AGENTS.md (or CLAUDE.md) from the repository root down to cwd, with its contents, in one ssh call."""
    loc = _remote.parse(str(cwd))
    root = _remote_git_root(cwd)
    root_path = str(root).split(":", 1)[1] if root is not None else loc.path
    dirs = list(reversed(_dirs_to_root(loc.path, root_path)))
    try:
        return _remotehost.read_first_of(loc.host, dirs, PROJECT_FILES)
    except _remote.RemoteError:
        return []


def environment(cwd: Path, remote: dict[str, Any] | None = None, *, include_date: bool = True) -> str:
    """Five lines about the machine the session's commands run on. For a remote cwd the values come from the
    given probe dict, else the last probe of that host, else one probe now; the cwd line is the cwd's own path
    (the host's last probe may have been another folder)."""
    if _remotehost.is_remote(cwd):
        loc = _remote.parse(str(cwd))
        info = remote or _remotehost.known_host(loc.host) or None
        if info is None:
            try:
                info = _remotehost.probe(loc.host, loc.path)
            except _remote.RemoteError:
                info = {}
        if info.get("os") == "Darwin":
            os_name = f"macOS {info.get('macos')}".strip()
        else:
            os_name = f"{info.get('os')} {info.get('release')}".strip()
        shell = Path(str(info.get("shell") or "sh")).name
        lines = [f"cwd: {loc.path}", f"os: {os_name} ({info.get('machine')})",
                 f"shell: {shell} (commands run in bash -lc)"]
        if include_date:
            lines.append(f"date: {time.strftime('%Y-%m-%d')}")
        root = _remote_git_root(cwd)
        if root is not None:
            lines.append(f"git repository: {str(root).split(':', 1)[1]}")
        return "\n".join(lines)
    system = platform.system()
    os_name = f"macOS {platform.mac_ver()[0]}" if system == "Darwin" else f"{system} {platform.release()}"
    shell = osutil.shell_name()
    shell_line = (f"shell: {shell} (commands run in PowerShell)" if osutil.IS_WINDOWS
                  else f"shell: {shell} (commands run in bash -lc)")
    lines = [f"os: {os_name} ({platform.machine()})", shell_line]
    if include_date:
        lines.append(f"date: {time.strftime('%Y-%m-%d')}")
    if not getattr(sys, "frozen", False) and sys.executable:
        env_var = "$env:UMIVO_PYTHON" if osutil.IS_WINDOWS else "$UMIVO_PYTHON"
        py_path = (os.environ.get("UMIVO_PYTHON") or "").strip() or sys.executable
        lines.append(f"python: {py_path} (env {env_var})")
    mcp_cmd = own_command() + " mcp"
    if os.environ.get("UMIVO_WEB_CLOUD") == "1":
        mcp_oauth_hint = "OAuth loopback sign-in needs Desktop; in cloud pass --header Authorization=Bearer ..."
    else:
        mcp_oauth_hint = (
            "OAuth servers e.g. Figma (https://mcp.figma.com/mcp): add first, then user signs in via /mcp "
            "or terminal `umivo mcp login NAME`"
        )
    lines.append(
        f"mcp cli: `{mcp_cmd} list|add NAME --url URL|add NAME -- CMD...|remove NAME|tools SERVER [TOOL]|"
        f"call SERVER TOOL '{{...}}'` ({mcp_oauth_hint})"
    )
    # Share the machine-specific prefix across local projects.
    lines.append(f"cwd: {cwd}")
    root = git_root(cwd)
    if root:
        lines.append(f"git repository: {root}")
    return "\n".join(lines)


def user_file() -> Path | None:
    """The person's own instructions for every session: AGENTS.md in $UMIVO_HOME."""
    f = auth.home() / "AGENTS.md"
    return f if f.is_file() else None


FRONT_MATTER_MAX_CHARS = 65_536


def front_matter(text: str | Iterator[str]) -> dict[str, str]:
    """The `key: value` lines between the two `---` lines that open a SKILL.md; a value may be quoted, or run over
    indented lines after `>` or `|`. Nothing else of YAML is read: a skill needs its name and description only."""
    lines = iter(text.splitlines()) if isinstance(text, str) else text
    if next(lines, "").strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    seen_chars = 0
    for line in lines:
        seen_chars += len(line)
        if seen_chars > FRONT_MATTER_MAX_CHARS:
            break
        if line.rstrip() == "---":
            break
        if key and line[:1] in (" ", "\t"):
            out[key] = (out[key] + " " + line.strip()).strip()
            continue
        name, sep, value = line.partition(":")
        if not sep or not name.strip() or name.lstrip().startswith("#"):
            continue
        key, value = name.strip(), value.strip()
        if value in (">", "|", ">-", "|-"):
            value = ""
        elif len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
            value = value[1:-1]
        out[key] = value
    return out


def skill_dirs(cwd: Path, project: bool = True) -> list[Path]:
    """Where skills are looked for: shared personal (~/.agents/skills outside cloud mode), Umivo's own,
    then (in a folder they trust) the repository's and cwd's."""
    dirs: list[Path] = []
    if os.environ.get("UMIVO_WEB_CLOUD") != "1":
        dirs.append(Path.home() / ".agents" / "skills")
    dirs.append(auth.home().absolute() / "skills")
    if project:
        cwd = cwd.resolve()
        for base in dict.fromkeys([git_root(cwd) or cwd, cwd]):
            dirs += [base / ".agents" / "skills", base / ".umivo" / "skills"]
    return dirs


def skills(cwd: Path, project: bool = True, remote: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Skills as the Agent Skills format has them: a directory with a SKILL.md that opens with a name and a
    description. One entry per name; a later directory (the project's) replaces an earlier one (the person's).
    In a remote session only the project's skills exist: the person's own files are local and the model cannot
    read them there. Remote is decided by the cwd alone."""
    if _remotehost.is_remote(cwd):
        return _remote_skills(cwd, project)
    found: dict[str, dict[str, str]] = {}
    for root in skill_dirs(cwd, project):
        for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
            try:
                with f.open(encoding="utf-8-sig", errors="replace") as source:
                    meta = front_matter(source)
            except OSError:
                continue
            name = meta.get("name") or f.parent.name
            found[name] = {"name": name, "description": " ".join((meta.get("description") or "").split())[:500],
                           "path": str(f), "model_invocation": _model_invocation(meta.get("disable-model-invocation"))}
    return list(found.values())


def _model_invocation(value: str | None) -> bool:
    """Whether a skill may be offered to the model. `disable-model-invocation: true` (or yes) in a SKILL.md's
    frontmatter keeps it out of the model's context while leaving it available to the person as a slash command."""
    return (value or "").strip().lower() not in ("true", "yes", "1")


def _remote_skills(cwd: Path, project: bool = True) -> list[dict[str, str]]:
    if not project:
        return []
    loc = _remote.parse(str(cwd))
    root = _remote_git_root(cwd)
    root_path = str(root).split(":", 1)[1] if root is not None else loc.path
    dirs: list[str] = []
    for base in dict.fromkeys([root_path, loc.path]):
        dirs += [f"{base}/.agents/skills", f"{base}/.umivo/skills"]
    try:
        entries = _remotehost.list_skills(loc.host, dirs)
    except _remote.RemoteError:
        return []
    found: dict[str, dict[str, str]] = {}
    for path, data in entries:
        meta = front_matter(data[:8000].decode("utf-8", errors="replace"))
        name = meta.get("name") or Path(path).parent.name
        found[name] = {"name": name, "description": " ".join((meta.get("description") or "").split())[:500],
                       "path": path,
                       "model_invocation": _model_invocation(meta.get("disable-model-invocation"))}
    return list(found.values())


def memory_project(cwd: Path | None, chat_dir: Path | None = None) -> str | None:
    """Worktrees share their trusted project's notes, chats without a project only read global notes."""
    if chat_dir is not None:
        selected = project_path(info(chat_dir))
        cwd = Path(selected) if selected else None
    if cwd is None or _remotehost.is_remote(cwd):
        return None
    with reuse_git_root():
        if trust(cwd) is not True:
            return None
        return os.path.normcase(project_key(cwd))


def context_block(cwd: Path, max_chars: int = 40000, project: bool = True,
                  remote: dict[str, Any] | None = None, mcp_names: list[str] | None = None,
                  chat_dir: Path | None = None) -> str:
    """Environment and instructions, sent once at the start of a session as part of the first message: the person's
    own AGENTS.md, the project's, where the skills are, and which MCP servers there are. *project* is False in a
    folder the person does not trust, whose AGENTS.md and skills are then left out.
    Nothing is added for what is not there, so a session without these files starts as it always did. In a remote
    session the project's instructions and skills are read over ssh (one or two calls); the person's own skills and
    the MCP note are left out: both live on this machine, which the model cannot read."""
    with reuse_git_root():
        parts = [f"<environment>\n{environment(cwd, remote, include_date=False)}\n</environment>"]
        mine = user_file()
        instructions: list[tuple[str, str, str]] = []     # (tag, path shown, text)
        if mine:
            instructions.append(("user_instructions", str(mine),
                                 mine.read_text(encoding="utf-8", errors="replace")))
        if _remotehost.is_remote(cwd):
            if project:
                for path, data in _remote_project_files(cwd):
                    instructions.append(("project_instructions", path,
                                         data.decode("utf-8", errors="replace")))
            listed = _remote_skills(cwd, project)
        else:
            for f in project_files(cwd) if project else []:
                instructions.append(("project_instructions", str(f),
                                     f.read_text(encoding="utf-8", errors="replace")))
            listed = skills(cwd, project)
        for tag, path, text in instructions:
            if len(text) > max_chars:
                text = text[:max_chars] + f"\n…[truncated; full file: {path}]"
            parts.append(f'<{tag} path="{path}">\n{text.strip()}\n</{tag}>')
        listed = [s for s in listed if s["model_invocation"]]
        if listed:
            rows = "\n".join(f"- {s['name']}: {s['description']} ({s['path']})" for s in listed)
            parts.append("<skills>\nAvailable skills. Explicit invocations include the full instructions "
                         f"in the request.\n{rows}\n</skills>")
        if not _remotehost.is_remote(cwd):                 # no MCP note in a remote session: umivo mcp is local
            from umivo import mcp
            names = list(mcp.servers(load_settings())) if mcp_names is None else mcp_names
            if names:
                parts.append(mcp.note(names, own_command() + " mcp"))
        # Keep volatile facts after the stable project prefix, including across midnight.
        parts.append(f"<current_date>\n{time.strftime('%Y-%m-%d')}\n</current_date>")
        # Put mutable notes last so editing memory preserves the project prefix across fresh chats.
        if chat_dir and (auth.home() / "memory").is_dir():
            notes = memory.context(memory_project(cwd, chat_dir) if project else None)
            if notes:
                parts.append(notes)
    return "<context>\n" + "\n".join(parts) + "\n</context>\n\n"


def own_command() -> str:
    """Run this installation even if a login shell resets PATH. Bundled executables take Umivo's arguments directly."""
    import sys
    quoted = osutil.quote_shell_arg(sys.executable)
    prefix = f"& {quoted}" if osutil.IS_WINDOWS else quoted
    return prefix if getattr(sys, "frozen", False) else f"{prefix} -m umivo"
