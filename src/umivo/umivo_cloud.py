"""Umivo (umivo.pro) native provider integration: Google PKCE OAuth, Telegram phone-bot auth,
profile/model sync, and 5h / 7d / 30d subscription quota reader.

Standard library only (cross-platform macOS, Linux, Windows via osutil & auth.Store).
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import html
import http.client
import http.server
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable

from umivo import __version__
from umivo.runtime import auth, osutil

DEFAULT_ORIGIN = "https://umivo.pro"
API_KEY_ENV = "UMIVO_API_KEY"
DEFAULT_MODEL = "deepseek-v4.1-flash-1214"
DEFAULT_EFFORT = "low"
PERF_MIGRATION_FLAG = "umivo_perf_v2"
PROFILE_FILE = "umivo-profile.json"
TIMEOUT_S = 15.0

_IMAGE_ONLY_PREFIXES = ("gpt-image-", "dall-e", "imagen-", "whisper", "tts-", "text-embedding")
_QUOTA_WINDOWS = (("primary", 300, "window_5h"), ("secondary", 10080, "weekly"), ("monthly", 43200, "monthly"))


def _callback_html(title: str, heading: str, body: str, *, error: bool = False) -> str:
    border = "rgba(231,106,94,.35)" if error else "rgba(255,255,255,.1)"
    h1_color = "color:#e76a5e" if error else ""
    auto_close = "" if error else "<script>setTimeout(function(){try{window.close();}catch(_){}},1500);</script>"
    return (
        f'<!doctype html><html lang="ru"><head><meta charset="utf-8" />'
        f'<meta name="viewport" content="width=device-width,initial-scale=1" />'
        f"<title>{title}</title><style>"
        f'html,body{{margin:0;height:100%;background:#0b0e14;color:#eef2f7;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif;display:flex;align-items:center;justify-content:center}}'
        f".card{{max-width:400px;padding:28px 26px;border-radius:16px;border:1px solid {border};background:#12161f;text-align:center}}"
        f"h1{{margin:0 0 8px;font-size:18px;font-weight:600;{h1_color}}}"
        f"p{{margin:0;font-size:13.5px;line-height:1.5;color:#9aa6ba}}</style></head>"
        f'<body><div class="card"><h1>{heading}</h1><p>{body}</p></div>{auto_close}</body></html>'
    )


_CALLBACK_SUCCESS_HTML = _callback_html(
    "Umivo — Вход выполнен", "Вход в Umivo выполнен", "Можете закрыть эту вкладку и вернуться в приложение.",
)


def _callback_error_html(message: str) -> str:
    return _callback_html(
        "Umivo — Ошибка входа", "Не удалось завершить вход",
        html.escape(str(message or "Попробуйте снова в приложении.")), error=True,
    )


class UmivoError(Exception):
    """Human-readable error from Umivo auth or gateway status endpoints."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def origin() -> str:
    return ((os.environ.get("UMIVO_API_ORIGIN") or DEFAULT_ORIGIN).strip() or DEFAULT_ORIGIN).rstrip("/")


def public_origin() -> str:
    return ((os.environ.get("UMIVO_PUBLIC_ORIGIN") or DEFAULT_ORIGIN).strip() or DEFAULT_ORIGIN).rstrip("/")


def api_base() -> str:
    return f"{origin()}/v1"


def account_url() -> str:
    return f"{public_origin()}/account/"


def api_key() -> str | None:
    return (os.environ.get(API_KEY_ENV) or "").strip() or (auth.Store().api_keys().get(API_KEY_ENV) or "").strip() or None


def profile_path() -> Path:
    return auth.home() / PROFILE_FILE


def load_profile() -> dict[str, Any]:
    try:
        data = json.loads(profile_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_profile(profile: dict[str, Any]) -> None:
    osutil.atomic_write_text(profile_path(), json.dumps(profile, indent=1, ensure_ascii=False) + "\n", private=True)


def clear_profile() -> None:
    try:
        profile_path().unlink(missing_ok=True)
    except OSError:
        pass


def is_umivo_config(cfg: dict[str, Any] | None) -> bool:
    if not isinstance(cfg, dict):
        return False
    if cfg.get("api_key_env") == API_KEY_ENV:
        return True
    base = str(cfg.get("api_base") or "").strip().rstrip("/")
    base_root = base[:-3] if base.endswith("/v1") else base
    return bool(base_root) and base_root in {
        origin().rstrip("/"), public_origin().rstrip("/"), DEFAULT_ORIGIN.rstrip("/"),
        "https://gw.umivo.pro", "http://umivo-api:8080", "http://umivo-api.internal:8080",
    }


def is_chat_model(model_id: str) -> bool:
    low = str(model_id or "").strip().lower()
    return bool(low) and not low.startswith(_IMAGE_ONLY_PREFIXES)


def filter_chat_models(models: Any) -> list[str]:
    if not isinstance(models, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in models:
        mid = str(item or "").strip()
        if mid and is_chat_model(mid) and mid not in seen:
            seen.add(mid)
            out.append(mid)
    return out


def status_default_model(payload: Any) -> str | None:
    """Extract the admin-configured default text model from a `/v1/gateway/status` payload."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("default_model")
    if isinstance(raw, str) and raw.strip() and is_chat_model(raw):
        return raw.strip()
    desktop = payload.get("desktop_models")
    if isinstance(desktop, dict):
        dmid = desktop.get("defaultModelId")
        if isinstance(dmid, str) and dmid.strip():
            base = dmid.split(":", 1)[0].strip()
            if base and is_chat_model(base):
                return base
    return None


def pick_default_model(models: Any, preferred: str | None = None) -> str | None:
    chat_models = filter_chat_models(models)
    if not chat_models:
        return None
    if isinstance(preferred, str) and preferred.strip():
        want = preferred.strip().lower()
        for mid in chat_models:
            if mid.lower() == want:
                return mid
    for mid in chat_models:
        if mid.lower() == DEFAULT_MODEL:
            return mid
    return chat_models[0]


def cached_catalog() -> tuple[list[str], str | None]:
    """Return last known Umivo chat models and default model from `umivo-profile.json` without network I/O."""
    profile = load_profile()
    models = filter_chat_models(profile.get("models"))
    raw_pref = str(profile.get("default_model") or "").strip() or None
    if models:
        return models, pick_default_model(models, preferred=raw_pref)
    return [], raw_pref if (raw_pref and is_chat_model(raw_pref)) else None


def sync_connection_default(models: list[str], default_model: str | None = None) -> str | None:
    """Keep `umivo-profile.json` and any saved Umivo connection's default model aligned with the server."""
    chat_models = filter_chat_models(models)
    if not chat_models:
        return None
    resolved = pick_default_model(chat_models, preferred=default_model) or DEFAULT_MODEL
    profile = load_profile()
    if profile.get("models") != chat_models or profile.get("default_model") != resolved:
        updated_profile = dict(profile)
        updated_profile["models"] = chat_models
        updated_profile["default_model"] = resolved
        updated_profile["updated_at"] = time.time()
        try:
            save_profile(updated_profile)
        except OSError:
            pass
    try:
        from umivo import connections, session
        with session._settings_lock():
            raw = session.read_settings()
            if not isinstance(raw, dict) or not raw:
                return resolved
            data = connections.materialize(raw)
            changed = False
            active_cid = data.get("active_connection")
            conns = data.get("connections")
            if isinstance(conns, dict):
                for cid, entry in conns.items():
                    cfg = entry.get("config") if isinstance(entry, dict) else None
                    if not isinstance(cfg, dict) or not is_umivo_config(cfg):
                        continue
                    updated_cfg = dict(cfg)
                    if updated_cfg.get("model") != resolved:
                        updated_cfg["model"] = resolved
                    fitted = session.fit_effort(
                        updated_cfg.get("reasoning_effort"),
                        session.model_efforts(updated_cfg, resolved),
                    )
                    if fitted and updated_cfg.get("reasoning_effort") != fitted:
                        updated_cfg["reasoning_effort"] = fitted
                    if updated_cfg != cfg:
                        entry["config"] = updated_cfg
                        changed = True
                        if cid == active_cid:
                            connections.activate(data, cid)
            elif is_umivo_config(data):
                if data.get("model") != resolved:
                    data["model"] = resolved
                    changed = True
                fitted = session.fit_effort(data.get("reasoning_effort"), session.model_efforts(data, resolved))
                if fitted and data.get("reasoning_effort") != fitted:
                    data["reasoning_effort"] = fitted
                    changed = True
            if changed:
                session.write_settings(data)
    except Exception:  # noqa: BLE001
        pass
    return resolved


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _parse_iso_epoch(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_dt.timezone.utc)
    return dt.timestamp()


def _parse_json(raw: bytes) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None


def _extract_error(data: Any, fallback: str) -> str:
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str) and err.strip():
            return err.strip()
        if isinstance(data.get("message"), str) and data["message"].strip():
            return data["message"].strip()
    return fallback


def _request_json(
    url: str, *, method: str = "GET", body: dict[str, Any] | None = None,
    token: str | None = None, timeout: float = TIMEOUT_S,
) -> tuple[int, Any]:
    headers = {"Accept": "application/json", "User-Agent": f"umivo/{__version__}", "X-Umivo-Harness": "umivo"}
    raw_body: bytes | None = None
    if body is not None:
        raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=raw_body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=auth.ssl_context()) as resp:
            return int(resp.status), _parse_json(resp.read())
    except urllib.error.HTTPError as exc:
        try:
            return int(exc.code), _parse_json(exc.read())
        finally:
            exc.close()
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        raise UmivoError(f"Не удалось связаться с Umivo ({getattr(exc, 'reason', exc)})") from None


def _clear_local_caches() -> None:
    try:
        from umivo import limits
        limits.clear_cache("umivo")
    except Exception:  # noqa: BLE001
        pass
    try:
        from umivo import ui
        ui.invalidate_models_cache()
    except Exception:  # noqa: BLE001
        pass


def _store_profile_from_status(payload: dict[str, Any]) -> dict[str, Any]:
    user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
    sub = payload.get("subscription") if isinstance(payload.get("subscription"), dict) else {}
    models = filter_chat_models(payload.get("models"))
    default_model = pick_default_model(models, preferred=status_default_model(payload)) or ""
    profile = {
        "display_name": str(user.get("display_name") or "").strip(),
        "email": str(user.get("email") or "").strip(),
        "phone_display": str(user.get("phone_display") or "").strip(),
        "plan_code": str(sub.get("plan_code") or "free").strip(),
        "plan_title": str(sub.get("plan_title") or sub.get("plan_code") or "Free").strip(),
        "gateway_url": str(payload.get("gateway_url") or api_base()).strip(),
        "models": models,
        "default_model": default_model,
        "updated_at": time.time(),
    }
    try:
        save_profile(profile)
    except OSError:
        pass
    return profile


def profile_label(profile: dict[str, Any] | None = None) -> str:
    p = profile if profile is not None else load_profile()
    who = p.get("email") or p.get("phone_display") or p.get("display_name") or ""
    plan = p.get("plan_title") or p.get("plan_code") or ""
    return f"{who} · {plan}" if (who and plan) else str(who or plan or "")


def fetch_status(key: str | None = None, timeout: float = 12.0) -> dict[str, Any]:
    """Read live user, subscription, 5h/7d/30d quota, and showcase models from Umivo Gateway."""
    tok = (key or api_key() or "").strip()
    if not tok:
        raise UmivoError("Не выполнен вход в Umivo.", status=401)
    status, data = _request_json(f"{api_base()}/gateway/status", token=tok, timeout=timeout)
    if status >= 400 or not isinstance(data, dict) or not data.get("ok"):
        raise UmivoError(_extract_error(data, f"Ошибка Umivo Gateway (HTTP {status})"), status=status)
    _store_profile_from_status(data)
    return data


def _quota_percent(used_usd: Any, limit_usd: Any, used_units: Any, limit_units: Any) -> float | None:
    for used, limit in ((used_usd, limit_usd), (used_units, limit_units)):
        if isinstance(limit, (int, float)) and limit > 0 and isinstance(used, (int, float)):
            return max(0.0, min(100.0, (float(used) / float(limit)) * 100.0))
    return None


def limits_snapshot(key: str | None = None, timeout: float = 12.0) -> dict[str, Any]:
    """Return Umivo 5h, 7d, and 30d quota windows in Umivo's limits.py format."""
    base = {"source": "Umivo", "manage": account_url(), "service": "Umivo"}
    tok = (key or api_key() or "").strip()
    if not tok:
        return {**base, "state": "signed_out", "login": "umivo login umivo",
                "detail": "Войдите в аккаунт Umivo, чтобы видеть лимиты 5ч и 7д."}
    try:
        data = fetch_status(tok, timeout=timeout)
    except UmivoError as exc:
        if exc.status == 401:
            return {**base, "state": "signed_out", "login": "umivo login umivo", "detail": str(exc)}
        return {**base, "state": "error", "detail": str(exc)[:200]}

    sub = data.get("subscription") if isinstance(data.get("subscription"), dict) else {}
    quota = data.get("quota") if isinstance(data.get("quota"), dict) else {}
    windows: list[dict[str, Any]] = []
    for wid, mins, pref in _QUOTA_WINDOWS:
        pct = _quota_percent(
            quota.get(f"{pref}_used_usd"), quota.get(f"{pref}_limit_usd"),
            quota.get(f"{pref}_used"), quota.get(f"{pref}_limit"),
        )
        if pct is not None:
            windows.append({"id": wid, "minutes": mins, "used_percent": round(pct, 1),
                            "resets_at": _parse_iso_epoch(quota.get(f"{pref}_reset_at"))})
    if not windows:
        return {**base, "state": "error", "detail": "Umivo не вернул активные окна квот."}
    snap: dict[str, Any] = {
        **base,
        "state": "ok",
        "plan": str(sub.get("plan_title") or sub.get("plan_code") or "").strip(),
        "plan_code": str(sub.get("plan_code") or "").strip().lower(),
        "active_multiplier": max(1, int(quota.get("active_multiplier") or 1)),
        "windows": windows,
    }
    if quota.get("boost_until"):
        snap["boost_until"] = quota["boost_until"]
    if isinstance(data.get("quota_double"), dict):
        snap["quota_double"] = data["quota_double"]
    if isinstance(data.get("renewal"), dict):
        snap["renewal"] = data["renewal"]
    return snap


def set_auto_renewal(cancel_at_period_end: bool, *, key: str | None = None, timeout: float = 12.0) -> dict[str, Any]:
    """Toggle auto-renewal (`cancel_at_period_end`) via Umivo Gateway API key."""
    tok = (key or api_key() or "").strip()
    if not tok:
        raise UmivoError("Не выполнен вход в Umivo.", status=401)
    status, data = _request_json(
        f"{api_base()}/gateway/subscription/renewal",
        method="POST",
        token=tok,
        body={"cancel_at_period_end": bool(cancel_at_period_end)},
        timeout=timeout,
    )
    if status >= 400 or not isinstance(data, dict) or not data.get("ok"):
        raise UmivoError(_extract_error(data, f"Ошибка управления автопродлением (HTTP {status})"), status=status)
    try:
        from umivo import limits
        limits.clear_cache("umivo")
    except Exception:
        pass
    return data


def _finish_sign_in(key: str, *, gateway_url: str | None = None, activate: bool = True) -> dict[str, Any]:
    clean_key = key.strip()
    if not clean_key:
        raise UmivoError("Umivo не вернул API-ключ для сессии.")
    auth.Store().set_api_key(API_KEY_ENV, clean_key)
    status_data: dict[str, Any] = {}
    try:
        status_data = fetch_status(clean_key)
    except UmivoError:
        pass
    models = filter_chat_models(status_data.get("models"))
    resolved_base = (
        api_base().rstrip("/") if os.environ.get("UMIVO_USE_INTERNAL_GATEWAY") == "1"
        else str(status_data.get("gateway_url") or gateway_url or api_base()).strip().rstrip("/")
    )
    default_model = pick_default_model(models, preferred=status_default_model(status_data)) or DEFAULT_MODEL
    if activate:
        activate_connection(gateway_url=resolved_base, models=models or None, default_model=default_model)
    _clear_local_caches()
    return {
        "api_key": clean_key, "gateway_url": resolved_base,
        "user": status_data.get("user") if isinstance(status_data.get("user"), dict) else {},
        "subscription": status_data.get("subscription") if isinstance(status_data.get("subscription"), dict) else {},
        "quota": status_data.get("quota") if isinstance(status_data.get("quota"), dict) else {},
        "models": models, "default_model": default_model,
    }


def default_effort(model: Any) -> str:
    """Only new Flash profiles opt out of reasoning. Keep saved user choices and legacy migrations intact."""
    return "none" if str(model or "").strip().lower() == DEFAULT_MODEL else DEFAULT_EFFORT


def _should_migrate_effort(model: Any, effort: Any) -> bool:
    eff = str(effort or "").strip().lower()
    mdl = str(model or "").strip().lower()
    return eff == "xhigh" or (eff == "medium" and (not mdl or mdl.startswith("deepseek-")))


def activate_connection(
    *, gateway_url: str | None = None, models: list[str] | None = None, default_model: str | None = None,
) -> str:
    """Create or update the named 'Umivo' connection in config.json and make it active."""
    from umivo import connections, session
    from umivo.runtime import providers

    base = (gateway_url or api_base()).rstrip("/")
    with session._settings_lock():
        data = connections.materialize(session.load_settings())
        found_cid = None
        for cid, profile in data["connections"].items():
            cfg = profile.get("config") if isinstance(profile, dict) else None
            if not isinstance(cfg, dict):
                continue
            cfg_base = str(cfg.get("api_base") or "").rstrip("/")
            if cfg.get("api_key_env") == API_KEY_ENV or cfg_base == base or session.service_of(str(cfg.get("provider") or ""), cfg_base) == "umivo":
                found_cid = cid
                break
        if found_cid is None:
            found_cid = "umivo" if "umivo" not in data["connections"] else f"umivo-{secrets.token_hex(4)}"
            data["connections"][found_cid] = {
                "name": "Umivo",
                "config": {"provider": providers.RESPONSES, "api_base": base, "api_key_env": API_KEY_ENV,
                           "auth": "api_key", "model": default_model or DEFAULT_MODEL,
                           "reasoning_effort": default_effort(default_model or DEFAULT_MODEL)},
            }
            data[PERF_MIGRATION_FLAG] = True
        else:
            existing = data["connections"][found_cid]
            existing["name"] = existing.get("name") or "Umivo"
            cfg = dict(existing.get("config") or {})
            prev_prov = cfg.get("provider")
            next_prov = providers.RESPONSES if prev_prov in (None, "", providers.CHAT) else prev_prov
            cfg.update({"provider": next_prov, "api_base": base,
                        "api_key_env": API_KEY_ENV, "auth": "api_key"})
            if default_model:
                cfg["model"] = default_model
            elif not cfg.get("model"):
                cfg["model"] = DEFAULT_MODEL
            if not cfg.get("reasoning_effort"):
                cfg["reasoning_effort"] = default_effort(cfg["model"])
            elif not data.get(PERF_MIGRATION_FLAG) and _should_migrate_effort(cfg.get("model"), cfg["reasoning_effort"]):
                cfg["reasoning_effort"] = DEFAULT_EFFORT
            existing["config"] = cfg
            data[PERF_MIGRATION_FLAG] = True
        connections.activate(data, found_cid)
        session.write_settings(data)
        return found_cid


def migrate_saved_connection() -> bool:
    """One-time migration for existing Umivo Desktop/CLI installs from legacy openai-chat / heavy default effort
    to native openai-responses + low effort (preserves any future manual effort changes)."""
    from umivo import connections, session
    from umivo.runtime import providers

    with session._settings_lock():
        raw = session.read_settings()
        if not isinstance(raw, dict) or raw.get(PERF_MIGRATION_FLAG):
            return False
        data = connections.materialize(raw)
        changed = False
        saw_umivo = False
        active_cid = data.get("active_connection")
        for cid, profile in (data.get("connections") or {}).items():
            cfg = profile.get("config") if isinstance(profile, dict) else None
            if not isinstance(cfg, dict) or not is_umivo_config(cfg):
                continue
            saw_umivo = True
            updated = dict(cfg)
            if updated.get("provider") in (None, "", providers.CHAT):
                updated["provider"] = providers.RESPONSES
                changed = True
            if _should_migrate_effort(updated.get("model"), updated.get("reasoning_effort")):
                updated["reasoning_effort"] = DEFAULT_EFFORT
                changed = True
            if updated != cfg:
                profile["config"] = updated
                if cid == active_cid:
                    connections.activate(data, cid)
        if changed or saw_umivo:
            data[PERF_MIGRATION_FLAG] = True
            session.write_settings(data)
        return changed


def login_google(
    *, open_browser: Callable[[str], Any] | None = None, port: int = 0,
    timeout: float = 300.0, cancel: threading.Event | None = None, activate: bool = True,
) -> dict[str, Any]:
    """Authenticate with Umivo via Google OAuth 2.0 (PKCE S256 + local 127.0.0.1 callback)."""
    code_verifier = _base64url(os.urandom(32))
    code_challenge = _base64url(hashlib.sha256(code_verifier.encode("ascii")).digest())
    desktop_state = secrets.token_hex(16)
    done = threading.Event()
    cb_lock = threading.Lock()
    claimed = False
    result: dict[str, Any] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _send_html(self, status: int, body: str) -> None:
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _fail(self, status: int, html_msg: str, err_msg: str | None = None) -> None:
            self._send_html(status, _callback_error_html(html_msg))
            with cb_lock:
                if not done.is_set():
                    result["error"] = err_msg or html_msg
                    done.set()

        def do_GET(self) -> None:
            nonlocal claimed
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            with cb_lock:
                already_done = claimed or done.is_set()
            qs = urllib.parse.parse_qs(parsed.query)
            err = (qs.get("error") or [""])[0].strip()
            code = (qs.get("code") or [""])[0].strip()
            returned_state = (qs.get("state") or [""])[0].strip()
            if already_done:
                self._send_html(200 if returned_state == desktop_state else 400,
                                _CALLBACK_SUCCESS_HTML if returned_state == desktop_state
                                else _callback_error_html("Некорректный state авторизации."))
                return
            if err:
                return self._fail(200, err, f"Google OAuth: {err}")
            if not code or returned_state != desktop_state:
                return self._fail(400, "Некорректный state или отсутствует код авторизации.")
            with cb_lock:
                if claimed or done.is_set():
                    self._send_html(200, _CALLBACK_SUCCESS_HTML)
                    return
                claimed = True
            try:
                status, data = _request_json(
                    f"{origin()}/api/v1/auth/desktop/exchange", method="POST",
                    body={"code": code, "code_verifier": code_verifier}, timeout=20.0,
                )
            except UmivoError as exc:
                return self._fail(500, str(exc))
            if status >= 400 or not isinstance(data, dict) or not data.get("api_key"):
                return self._fail(400, _extract_error(data, f"Ошибка обмена кода авторизации (HTTP {status})"))
            self._send_html(200, _CALLBACK_SUCCESS_HTML)
            with cb_lock:
                result["api_key"] = str(data["api_key"])
                result["gateway_url"] = str(data.get("openai_gateway_url") or api_base())
                done.set()

    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        server.daemon_threads = True
    except OSError as exc:
        raise UmivoError(f"Не удалось открыть локальный порт для входа: {exc}") from None

    start_url = f"{origin()}/api/v1/auth/google/start?" + urllib.parse.urlencode({
        "client": "desktop", "next": f"http://127.0.0.1:{int(server.server_address[1])}/callback",
        "desktop_state": desktop_state, "code_challenge": code_challenge, "code_challenge_method": "S256",
    })
    threading.Thread(target=server.serve_forever, name="umivo-umivo-oauth", daemon=True).start()
    try:
        (open_browser or webbrowser.open)(start_url)
        deadline = time.monotonic() + max(5.0, float(timeout))
        while not done.is_set():
            if cancel is not None and cancel.is_set():
                raise UmivoError("Вход через Google отменён.")
            if time.monotonic() >= deadline:
                raise UmivoError("Время ожидания входа через Google истекло (5 мин).")
            done.wait(timeout=0.25)
    finally:
        server.shutdown()
        server.server_close()

    if result.get("error"):
        raise UmivoError(str(result["error"]))
    return _finish_sign_in(str(result.get("api_key") or ""), gateway_url=result.get("gateway_url"), activate=activate)


def start_phone(phone: str, timeout: float = TIMEOUT_S) -> dict[str, Any]:
    """Start phone-bot (@umivoai) verification challenge on Umivo."""
    clean = str(phone or "").strip()
    if not clean:
        raise UmivoError("Введите номер телефона.")
    status, data = _request_json(f"{origin()}/api/v1/auth/phone/start", method="POST", body={"phone": clean}, timeout=timeout)
    if status >= 400 or not isinstance(data, dict) or not data.get("challenge_id"):
        raise UmivoError(_extract_error(data, f"Не удалось начать вход по телефону (HTTP {status})"), status=status)
    return data


def wait_phone_exchange(challenge_id: str, *, timeout: float = 300.0, cancel: threading.Event | None = None) -> str:
    """Listen to Umivo phone SSE stream until Telegram @umivoai confirms the contact."""
    url = f"{origin()}/api/v1/auth/phone/stream?" + urllib.parse.urlencode({"challenge_id": challenge_id})
    req = urllib.request.Request(
        url, headers={"Accept": "text/event-stream", "User-Agent": f"umivo/{__version__}", "X-Umivo-Harness": "umivo"}, method="GET",
    )
    deadline = time.monotonic() + max(5.0, float(timeout))
    try:
        resp = urllib.request.urlopen(req, timeout=30.0, context=auth.ssl_context())
    except urllib.error.HTTPError as exc:
        try:
            body_bytes = exc.read()
        finally:
            exc.close()
        raise UmivoError(_extract_error(_parse_json(body_bytes), f"Ошибка потока подтверждения (HTTP {exc.code})"), status=exc.code) from None
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
        raise UmivoError(f"Не удалось подключиться к потоку подтверждения ({getattr(exc, 'reason', exc)})") from None

    with resp:
        raw_sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
        if raw_sock is not None:
            try:
                raw_sock.settimeout(1.0)
            except OSError:
                pass
        event_name, data_lines = "message", []

        def flush_frame() -> str | None:
            nonlocal event_name, data_lines
            if not data_lines:
                event_name = "message"
                return None
            ev, raw_data = event_name, "\n".join(data_lines)
            event_name, data_lines = "message", []
            try:
                payload = json.loads(raw_data)
            except ValueError:
                payload = None
            if ev == "verified" and isinstance(payload, dict) and payload.get("exchange_code"):
                return str(payload["exchange_code"])
            if ev == "expired":
                raise UmivoError("Время подтверждения номера в Telegram истекло. Попробуйте снова.")
            return None

        while True:
            if cancel is not None and cancel.is_set():
                raise UmivoError("Вход по телефону отменён.")
            if time.monotonic() >= deadline:
                raise UmivoError("Время подтверждения номера истекло (5 мин).")
            try:
                line_bytes = resp.readline()
            except TimeoutError:
                continue
            except OSError as exc:
                if "timed out" in str(exc).lower():
                    continue
                raise UmivoError(f"Поток подтверждения прервался ({exc})") from None
            if not line_bytes:
                code = flush_frame()
                if code:
                    return code
                raise UmivoError("Поток подтверждения закрылся до завершения входа.")
            line = line_bytes.decode("utf-8", "replace").rstrip("\r\n")
            if line == "":
                code = flush_frame()
                if code:
                    return code
            elif line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())


def complete_phone(exchange_code: str, *, timeout: float = TIMEOUT_S, activate: bool = True) -> dict[str, Any]:
    """Exchange verified phone-bot code for a live Umivo API key and sync profile/models."""
    status, data = _request_json(
        f"{origin()}/api/v1/auth/phone/complete", method="POST", body={"exchange_code": exchange_code}, timeout=timeout,
    )
    if status >= 400 or not isinstance(data, dict):
        raise UmivoError(_extract_error(data, f"Не удалось завершить вход по телефону (HTTP {status})"), status=status)
    key = str(data.get("canvas_api_key") or data.get("api_key") or "").strip()
    if not key:
        raise UmivoError("Umivo не вернул ключ после подтверждения телефона.")
    return _finish_sign_in(key, gateway_url=data.get("gateway_url"), activate=activate)


def logout() -> bool:
    """Revoke desktop session key on Umivo (best effort) and remove local key + cached profile."""
    store = auth.Store()
    saved = (store.api_keys().get(API_KEY_ENV) or "").strip()
    had_any = bool(saved or profile_path().exists())
    if saved:
        try:
            _request_json(f"{origin()}/api/v1/auth/desktop/logout", method="POST", token=saved, timeout=8.0)
        except UmivoError:
            pass
    store.set_api_key(API_KEY_ENV, None)
    clear_profile()
    _clear_local_caches()
    return had_any
