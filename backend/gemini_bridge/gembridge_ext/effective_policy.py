"""Read-only projection of live plugin and engine settings."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .builtin_plugins import get_disabled_builtin_plugins


@dataclass(frozen=True, slots=True)
class EffectivePolicy:
    collab_mode: str
    collab_plugin_enabled: bool
    codex_enabled: bool
    codex_auto_call: bool
    agy_enabled: bool
    agy_auto_call: bool
    gemini_web_enabled: bool
    copilot_web_enabled: bool
    review_mode: str
    cw_review_mode: str
    git_auto_commit: bool
    scout_plugin_enabled: bool
    scout_read_mode: str
    scout_audit_mode: str

    @property
    def collab_enabled(self) -> bool:
        return self.collab_plugin_enabled and self.collab_mode != "off"

    # Web engines have no separate auto-call switch.
    @property
    def gemini_web_auto_call(self) -> bool:
        return self.gemini_web_enabled

    @property
    def copilot_web_auto_call(self) -> bool:
        return self.copilot_web_enabled

    @property
    def scout_available(self) -> bool:
        return self.scout_read_mode != "off" or self.scout_audit_mode != "off"


def effective_scout_modes(state_dir: Path | None, *, plugin_enabled: bool | None = None) -> tuple[bool, str, str]:
    off = False, "off", "off"
    if state_dir is None:
        return off
    try:
        if plugin_enabled is None:
            plugin_enabled = "builtin_project_inspect" not in get_disabled_builtin_plugins(state_dir)
        if not plugin_enabled:
            return off
        from .ai_reviewer import is_flash_model_ready
        ready, cfg, _ = is_flash_model_ready(state_dir)
        if not ready:
            return off
        read, audit = cfg["scoutReadMode"], cfg["scoutAuditMode"]
        if read in ("off", "smart", "all") and audit in ("off", "smart", "all"):
            return read != "off" or audit != "off", read, audit
    except Exception:
        pass
    return off


def resolve_effective_policy(
    state_dir: Path | None, *, cfg: dict[str, Any] | None = None, get_config_fn=None,
) -> EffectivePolicy:
    from .multi_engine.config import _sanitize_config, get_multi_engine_config

    try:
        disabled = get_disabled_builtin_plugins(state_dir) if state_dir is not None else set()
        collab = "builtin_multi_engine" not in disabled
        scout = "builtin_project_inspect" not in disabled and state_dir is not None
        if get_config_fn is not None:
            cfg = get_config_fn(state_dir, include_env=False)
        if cfg is not None:
            cfg = _sanitize_config(cfg)
        elif state_dir is not None:
            cfg = get_multi_engine_config(state_dir, include_env=False)
        else:
            cfg = {}
        mode = cfg.get("mode", "off")
        active = collab and mode == "auto"
        web = active and (cfg["geminiWebEnabled"] or cfg["geminiWeb2Enabled"])
        cw = active and cfg["copilotWebEnabled"]
        codex = active and cfg["codexEnabled"]
        agy = active and cfg["agyEnabled"]
        _, read, audit = effective_scout_modes(state_dir, plugin_enabled=scout)
        return EffectivePolicy(
            collab_mode=mode, collab_plugin_enabled=collab,
            codex_enabled=codex, codex_auto_call=codex and cfg["codexAutoCall"],
            agy_enabled=agy, agy_auto_call=agy and cfg["agyAutoCall"],
            gemini_web_enabled=web, copilot_web_enabled=cw,
            # Classifiers distinguish disabled review from an unavailable engine.
            review_mode=cfg["geminiWebClosedLoopReview"] if active else "off",
            cw_review_mode=cfg["copilotWebClosedLoopReview"] if active else "off",
            git_auto_commit=bool(cfg.get("gitAutoCommit")),
            scout_plugin_enabled=scout, scout_read_mode=read, scout_audit_mode=audit,
        )
    except Exception:
        return EffectivePolicy(
            collab_mode="off", collab_plugin_enabled=False,
            codex_enabled=False, codex_auto_call=False, agy_enabled=False, agy_auto_call=False,
            gemini_web_enabled=False, copilot_web_enabled=False, review_mode="off", cw_review_mode="off",
            git_auto_commit=False, scout_plugin_enabled=False, scout_read_mode="off", scout_audit_mode="off",
        )
