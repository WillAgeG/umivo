"""Tests for admin-configured default_model propagation and stale Umivo model reconciliation."""
from __future__ import annotations

import json

import test_workbench as wb
from umivo import session, ui, umivo_cloud
from umivo.runtime import auth

client = wb.client


def _seed_umivo_connection(stale_model: str = "minimax-m4") -> None:
    auth.Store().set_api_key(umivo_cloud.API_KEY_ENV, "umv_test_key_123")
    umivo_cloud.activate_connection(
        gateway_url="https://umivo.pro/v1",
        models=[stale_model],
        default_model=stale_model,
    )
    ui.invalidate_models_cache()


def test_auth_list_models_parses_umivo_default(monkeypatch):
    monkeypatch.setattr(
        auth,
        "get_json",
        lambda url, token, timeout=5: {
            "object": "list",
            "default_model": "deepseek-v4.1-flash-1214",
            "data": [
                {"id": "gpt-6.3-astra", "umivo_badge": "Умнейшая"},
                {"id": "deepseek-v4.1-flash-1214", "umivo_badge": "Рекомендуем", "umivo_default": True},
            ],
        },
    )
    items = auth.list_models("tok", "https://umivo.pro/v1")
    by_slug = {item["slug"]: item for item in items}
    assert by_slug["deepseek-v4.1-flash-1214"]["default"] is True
    assert by_slug["deepseek-v4.1-flash-1214"]["badge"] == "Рекомендуем"
    assert "default" not in by_slug["gpt-6.3-astra"]


def test_auth_list_models_falls_back_to_top_level_default_model(monkeypatch):
    monkeypatch.setattr(
        auth,
        "get_json",
        lambda url, token, timeout=5: {
            "object": "list",
            "default_model": "gpt-6.3-astra",
            "data": [
                {"id": "deepseek-v4.1-flash-1214"},
                {"id": "gpt-6.3-astra"},
            ],
        },
    )
    items = auth.list_models("tok", "https://umivo.pro/v1")
    by_slug = {item["slug"]: item for item in items}
    assert by_slug["gpt-6.3-astra"]["default"] is True
    assert "default" not in by_slug["deepseek-v4.1-flash-1214"]


def test_status_default_model_and_pick_default_model():
    assert umivo_cloud.status_default_model({"default_model": "deepseek-v4.1-flash-1214"}) == "deepseek-v4.1-flash-1214"
    assert (
        umivo_cloud.status_default_model({"desktop_models": {"defaultModelId": "gpt-6.3-astra:high"}})
        == "gpt-6.3-astra"
    )
    assert (
        umivo_cloud.pick_default_model(
            ["gpt-6.3-astra", "deepseek-v4.1-flash-1214", "gpt-image-2.6-sunburst"],
            preferred="gpt-6.3-astra",
        )
        == "gpt-6.3-astra"
    )
    assert (
        umivo_cloud.pick_default_model(
            ["gpt-6.3-astra", "deepseek-v4.1-flash-1214"],
            preferred="minimax-m4",
        )
        == "deepseek-v4.1-flash-1214"
    )


def test_new_dialog_uses_admin_default_and_drops_stale_draft_model(client, monkeypatch):
    _seed_umivo_connection(stale_model="minimax-m4")

    live_default = {"model": "deepseek-v4.1-flash-1214"}

    def fake_get_json(url, token, timeout=5):
        return {
            "object": "list",
            "default_model": live_default["model"],
            "data": [
                {"id": "gpt-6.3-astra", "umivo_default": live_default["model"] == "gpt-6.3-astra"},
                {"id": "deepseek-v4.1-flash-1214", "umivo_default": live_default["model"] == "deepseek-v4.1-flash-1214"},
                {"id": "gpt-image-2.6-sunburst"},
            ],
        }

    monkeypatch.setattr(auth, "get_json", fake_get_json)

    # 1. Fetching /api/models discovers live admin default and updates saved Umivo connection.
    st, reply = client.request("/api/models?refresh=1")
    assert st == 200, reply
    assert reply["models"] == ["gpt-6.3-astra", "deepseek-v4.1-flash-1214"]
    assert reply["default_model"] == "deepseek-v4.1-flash-1214"
    assert reply["current"] == "deepseek-v4.1-flash-1214"

    # 2. Overview and new_config immediately reflect admin default instead of stale minimax-m4.
    st_ov, ov = client.request("/api/state")
    assert st_ov == 200, ov
    assert ov["model"] == "deepseek-v4.1-flash-1214"
    assert ov["default_model"] == "deepseek-v4.1-flash-1214"

    # 3. POST /api/sessions ignores a stale removed draft model (minimax-m4) from old browser localStorage.
    st_new, created = client.request(
        "/api/sessions",
        {"cwd": str(client.hub.cwd), "model": "minimax-m4", "models_scope": ov["models_scope"]},
    )
    assert st_new == 200, created
    assert created["state"]["model"] == "deepseek-v4.1-flash-1214"

    # 4. POST /api/sessions still respects a valid draft model picked explicitly by the user.
    st_pick, picked = client.request(
        "/api/sessions",
        {"cwd": str(client.hub.cwd), "model": "gpt-6.3-astra", "models_scope": ov["models_scope"]},
    )
    assert st_pick == 200, picked
    assert picked["state"]["model"] == "gpt-6.3-astra"

    # 5. If admin switches defaultModel to gpt-6.3-astra, the next refresh + new session switches automatically.
    live_default["model"] = "gpt-6.3-astra"
    st2, reply2 = client.request("/api/models?refresh=1")
    assert st2 == 200 and reply2["default_model"] == "gpt-6.3-astra"
    st_new2, created2 = client.request("/api/sessions", {"cwd": str(client.hub.cwd)})
    assert st_new2 == 200
    assert created2["state"]["model"] == "gpt-6.3-astra"


def test_existing_dialog_reconciles_removed_model_but_keeps_valid_model(client, monkeypatch):
    _seed_umivo_connection(stale_model="minimax-m4")

    # Create two historical sessions BEFORE the catalog update: one on removed minimax-m4, one on still-valid gpt-6.3-astra.
    stale_dir = session.create(client.hub.cwd, interactive=True, overrides={"model": "minimax-m4"})
    valid_dir = session.create(client.hub.cwd, interactive=True, overrides={"model": "gpt-6.3-astra"})
    assert json.loads((stale_dir / "config.json").read_text(encoding="utf-8"))["model"] == "minimax-m4"
    assert json.loads((valid_dir / "config.json").read_text(encoding="utf-8"))["model"] == "gpt-6.3-astra"

    monkeypatch.setattr(
        auth,
        "get_json",
        lambda url, token, timeout=5: {
            "object": "list",
            "default_model": "deepseek-v4.1-flash-1214",
            "data": [
                {"id": "gpt-6.3-astra"},
                {"id": "deepseek-v4.1-flash-1214", "umivo_default": True},
            ],
        },
    )

    # Opening the stale session and fetching its models reconciles it cleanly to deepseek-v4.1-flash-1214.
    st_m, m_reply = client.request(f"/api/sessions/{stale_dir.name}/models?refresh=1")
    assert st_m == 200, m_reply
    assert m_reply["current"] == "deepseek-v4.1-flash-1214"
    assert m_reply["default_model"] == "deepseek-v4.1-flash-1214"
    assert client.hub.controller(stale_dir.name).agent.cfg["model"] == "deepseek-v4.1-flash-1214"
    assert json.loads((stale_dir / "config.json").read_text(encoding="utf-8"))["model"] == "deepseek-v4.1-flash-1214"

    # Opening another stale session AFTER catalog is cached reconciles immediately on Controller.__init__ (GET /api/sessions/<id>).
    stale_dir_2 = session.create(client.hub.cwd, interactive=True, overrides={"model": "claude-sonnet-5-5"})
    st_s, s_reply = client.request(f"/api/sessions/{stale_dir_2.name}")
    assert st_s == 200, s_reply
    assert s_reply["state"]["model"] == "deepseek-v4.1-flash-1214"
    assert json.loads((stale_dir_2 / "config.json").read_text(encoding="utf-8"))["model"] == "deepseek-v4.1-flash-1214"

    # Opening the valid gpt-6.3-astra session leaves its model untouched!
    st_v, v_reply = client.request(f"/api/sessions/{valid_dir.name}")
    assert st_v == 200, v_reply
    assert v_reply["state"]["model"] == "gpt-6.3-astra"
    st_vm, vm_reply = client.request(f"/api/sessions/{valid_dir.name}/models?refresh=1")
    assert st_vm == 200, vm_reply
    assert vm_reply["current"] == "gpt-6.3-astra"
    assert json.loads((valid_dir / "config.json").read_text(encoding="utf-8"))["model"] == "gpt-6.3-astra"
