"""Profile persistence helpers and provider model discovery for AI review."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import urllib.parse
import urllib.request
from uuid import uuid4

from . import ai_reviewer as review

_CONNECTION = ("provider", "baseUrl", "model", "apiKey")
_VERIFICATION = ("verifiedFingerprint", "verifiedAt", "verifiedLatencyMs")
_MODES = ("scoutReadMode", "scoutAuditMode")


def _mode(value):
    return value if value in ("smart", "all", "off") else "smart"


def _profile(pid, data, previous=None):
    fields = review._sanitize_config(data, previous)
    result = {key: fields[key] for key in _CONNECTION}
    name = str(data.get("name") or (previous or {}).get("name") or "").strip()
    result.update(id=pid, name=name or fields["model"] or fields["provider"])
    source = data if previous is None else previous
    if previous and any(result[k] != previous[k] for k in _CONNECTION):
        source = {}
    for key in _VERIFICATION:
        default = review.DEFAULT_CONFIG[key]
        value = source.get(key)
        result[key] = value if type(value) is type(default) else default
    result["verifiedLatencyMs"] = max(0, result["verifiedLatencyMs"])
    return result


def _sync(cfg, by_id, active):
    if active not in by_id:
        active = next(iter(by_id))
    cfg.update(profiles=list(by_id.values()), activeProfileId=active)
    cfg.update({k: by_id[active][k] for k in _CONNECTION + _VERIFICATION})
    return cfg


def normalize_config(raw):
    data = raw if isinstance(raw, dict) else {}
    cfg = review._sanitize_config(data)
    version = data.get("configVersion")
    cfg["configVersion"] = max(1, version) if type(version) is int else 1
    cfg.update({k: _mode(data.get(k)) for k in _MODES})
    profiles = {}
    if isinstance(data.get("profiles"), list):
        for item in data["profiles"]:
            if isinstance(item, dict) and (pid := str(item.get("id") or "").strip()):
                profiles[pid] = _profile(pid, item)
    if not profiles:
        profiles["default"] = _profile("default", data)
    return _sync(cfg, profiles, str(data.get("activeProfileId") or ""))


def merge_config(existing, payload):
    cfg = {**existing, **review._sanitize_config(payload, existing)}
    cfg.update({k: _mode(payload.get(k, existing[k])) for k in _MODES})
    profiles = {p["id"]: p for p in existing["profiles"]}
    active = str(payload.get("activeProfileId") or existing["activeProfileId"]).strip()
    item = payload.get("profile")
    if isinstance(item, dict):
        pid = str(item.get("id") or "").strip() or uuid4().hex
        if payload.get("clearApiKey"):
            item = dict(item, clearApiKey=True)
        profiles[pid] = _profile(pid, item, profiles.get(pid, {}))
    elif active in profiles and any(k in payload for k in (*_CONNECTION, "clearApiKey")):
        profiles[active] = _profile(active, payload, profiles[active])
    delete = str(payload.get("deleteProfileId") or "")
    if len(profiles) > 1:
        profiles.pop(delete, None)
    if active not in profiles and existing["activeProfileId"] in profiles:
        active = existing["activeProfileId"]
    _sync(cfg, profiles, active)
    if any(cfg.get(k) != existing.get(k) for k in set(cfg) | set(existing) if k != "configVersion"):
        cfg["configVersion"] += 1
    return cfg


def connection_patch(existing, override):
    patch = dict(override) if isinstance(override, dict) else {}
    item = patch.get("profile")
    pid = patch.get("profileId") or patch.get("activeProfileId")
    if isinstance(item, dict):
        pid = item.get("id") or pid or uuid4().hex
        patch["profile"] = dict(item, id=pid)
    elif pid and not any(p["id"] == pid for p in existing["profiles"]):
        patch["profile"] = {k: patch[k] for k in (*_CONNECTION, "name", "clearApiKey") if k in patch}
        patch["profile"]["id"] = pid
    if pid:
        patch["activeProfileId"] = pid
    patch.pop("deleteProfileId", None)
    return patch


def set_verification(cfg, fingerprint, ms):
    fields = dict(verifiedFingerprint=fingerprint, verifiedAt=datetime.now(timezone.utc).isoformat(),
                  verifiedLatencyMs=ms)
    next(p for p in cfg["profiles"] if p["id"] == cfg["activeProfileId"]).update(fields)
    cfg.update(fields)


def clear_failed_verification(cfg, pid, fingerprint):
    for p in cfg["profiles"]:
        if p["id"] == pid and p["verifiedFingerprint"] and review.compute_config_fingerprint(p) == fingerprint:
            p["verifiedFingerprint"] = ""
            if pid == cfg["activeProfileId"]:
                cfg["verifiedFingerprint"] = ""
            return True
    return False


def get_public_profiles_fields(cfg):
    from .multi_engine.pilot_policy import SCOUT_AUDIT_HINTS, SCOUT_READ_HINTS

    if not cfg.get("profiles"):
        cfg = normalize_config(cfg)
    public = []
    for p in cfg["profiles"]:
        item = {k: p[k] for k in ("id", "name", "provider", "baseUrl", "model", "verifiedAt", "verifiedLatencyMs")}
        item.update(hasApiKey=bool(p["apiKey"]), apiKeyMasked=review._mask_secret(p["apiKey"]),
                    verified=review.is_config_verified(p)[0], configured=review.is_config_ready(p)[0])
        public.append(item)
    return dict(profiles=public, activeProfileId=cfg["activeProfileId"],
                scoutReadMode=cfg["scoutReadMode"], scoutAuditMode=cfg["scoutAuditMode"],
                scoutPrompts={"read": dict(SCOUT_READ_HINTS), "audit": dict(SCOUT_AUDIT_HINTS)})


_MAX_MODELS_RESPONSE_BYTES = 2 * 1024 * 1024


def _model_ids(url, headers, collection, field):
    request = urllib.request.Request(url, method="GET")
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    with urllib.request.urlopen(request, timeout=15) as response:
        raw = response.read(_MAX_MODELS_RESPONSE_BYTES + 1)
    if len(raw) > _MAX_MODELS_RESPONSE_BYTES:
        raise ValueError("Model list response too large")
    rows = json.loads(raw)[collection]
    if not isinstance(rows, list):
        raise ValueError("Invalid model list")
    names = set()
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get(field), str):
            name = row[field].strip()
            if name:
                names.add(name)
    return names


def fetch_provider_models(state_dir: Path, *, override=None) -> dict[str, Any]:
    try:
        existing = review.load_review_config(state_dir)
        cfg = merge_config(existing, connection_patch(existing, override))
        base, key, provider = (cfg[k] for k in ("baseUrl", "apiKey", "provider"))
        parts = urllib.parse.urlsplit(base)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or "?" in base or "#" in base or "\\" in base or parts.port == 0
                or any(c.isspace() or not c.isprintable() for c in base)):
            return {"ok": False, "error": "Invalid Base URL"}
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if provider == "gemini":
            url = base + "/models?" + urllib.parse.urlencode({"key": key})
            ids = {name.removeprefix("models/") for name in _model_ids(url, {}, "models", "name")}
        elif provider == "ollama":
            try:
                ids = _model_ids(f"{parts.scheme}://{parts.netloc}/api/tags", headers, "models", "name")
            except Exception:
                ids = _model_ids(base + "/models", headers, "data", "id")
        else:
            ids = _model_ids(base + "/models", headers, "data", "id")
        ids.discard("")
        return {"ok": True, "models": sorted(ids), "count": len(ids)}
    except Exception as exc:
        # Provider errors can contain a full URL with a Gemini key.
        return {"ok": False, "error": f"Model list request failed ({type(exc).__name__})"}
