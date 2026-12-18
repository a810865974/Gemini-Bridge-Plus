"""Python bridge for the dual-protocol Gemini Web network stream tap (v5).

v5 improvements over v4/v3:
- Hides host & API state behind non-enumerable `Symbol.for(...)` keys (no `window.__gwb*`).
- Stores XHR metadata in WeakMap instead of mutating `xhr.__gwb*` properties.
- Isolates stale WebChannel GET >=400 errors via monotonic turn generation.
- Supports targeted Redo retry filtering (`allowRid` / `ignoreRcid`) and buffer overflow protection.
- Uses `CdpSession.install_script_once` on persistent per-tab sessions to prevent
  `Page.addScriptToEvaluateOnNewDocument` script accumulation, and surfaces
  persistence registration status explicitly.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from .cdp_client import CdpSession

NET_TAP_VERSION = 6
_API_SYM_EXPR = "globalThis[Symbol.for('__lp_nt_api__')]"
_RUNTIME_JS_PATH = Path(__file__).with_name("net_tap_runtime.js")


def is_net_tap_enabled() -> bool:
    return os.environ.get("GEMINI_WEB_NET_TAP") != "0"


@lru_cache(maxsize=1)
def _load_runtime_factory_js() -> str:
    return _RUNTIME_JS_PATH.read_text(encoding="utf-8").strip()


def build_net_tap_install_script() -> str:
    factory_js = _load_runtime_factory_js()
    return (
        "(() => {\n"
        "  try {\n"
        f"    const api = {_API_SYM_EXPR};\n"
        f"    if (api && api.version === {NET_TAP_VERSION}) {{\n"
        f"      return {{ installed: true, already: true, version: {NET_TAP_VERSION} }};\n"
        "    }\n"
        f"    const factory = ({factory_js});\n"
        f"    const rt = factory({NET_TAP_VERSION});\n"
        "    const attached = rt.attachToGlobals(globalThis);\n"
        f"    return {{ installed: Boolean({_API_SYM_EXPR}), already: !attached, version: {NET_TAP_VERSION} }};\n"
        "  } catch (e) {\n"
        "    return { installed: false, error: (e && e.message) ? e.message : String(e) };\n"
        "  }\n"
        "})()"
    )


async def install_net_tap(cdp: CdpSession) -> dict[str, Any]:
    if not is_net_tap_enabled():
        return {"installed": False, "registered": False, "disabled": True}
    script = build_net_tap_install_script()
    registered = False
    reg_error: str | None = None
    try:
        ident = await cdp.install_script_once("gemini_web_net_tap", script, timeout=5.0)
        registered = bool(ident)
    except Exception as exc:
        reg_error = str(exc)
    try:
        res = await cdp.eval(script, timeout=5.0)
        out = dict(res) if isinstance(res, dict) else {"installed": False}
    except Exception as exc:
        out = {"installed": False, "error": str(exc)}
    out["registered"] = registered
    if reg_error:
        out["registrationError"] = reg_error
    return out


async def begin_net_tap_turn(
    cdp: CdpSession,
    task_id: str,
    *,
    allow_rid: str | None = None,
    ignore_rcid: str | None = None,
) -> dict[str, Any]:
    if not is_net_tap_enabled():
        return {"ok": False, "disabled": True}
    try:
        ver = await cdp.eval(f"({_API_SYM_EXPR} ? {_API_SYM_EXPR}.version : 0)", timeout=3.0)
    except Exception:
        ver = 0
    if ver != NET_TAP_VERSION:
        await install_net_tap(cdp)
    opts: dict[str, str] = {}
    if allow_rid:
        opts["allowRid"] = str(allow_rid)
    if ignore_rcid:
        opts["ignoreRcid"] = str(ignore_rcid)
    opts_arg = f", {json.dumps(opts)}" if opts else ""
    try:
        res = await cdp.eval(
            f"({_API_SYM_EXPR} ? {_API_SYM_EXPR}.beginTurn({json.dumps(str(task_id))}{opts_arg}) : {{ ok: false }})",
            timeout=5.0,
        )
        return res if isinstance(res, dict) else {"ok": False}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def build_read_net_tap_turn_expr(task_id: str, *, summary_only: bool = False) -> str:
    opts_expr = "{ summaryOnly: true }" if summary_only else "null"
    return (
        f"({_API_SYM_EXPR} ? {_API_SYM_EXPR}.getTurn({json.dumps(str(task_id))}, {opts_expr}) "
        f": {{ installed: false, found: false }})"
    )


async def read_net_tap_turn(
    cdp: CdpSession,
    task_id: str,
    *,
    summary_only: bool = False,
) -> dict[str, Any]:
    if not is_net_tap_enabled():
        return {"installed": False, "disabled": True, "found": False}
    try:
        res = await cdp.eval(
            build_read_net_tap_turn_expr(task_id, summary_only=summary_only),
            timeout=5.0,
        )
        return res if isinstance(res, dict) else {"installed": False, "found": False}
    except Exception as exc:
        return {"installed": False, "found": False, "error": str(exc)}


async def clear_net_tap_turn(cdp: CdpSession, task_id: str) -> None:
    if not is_net_tap_enabled():
        return
    try:
        await cdp.eval(
            f"({_API_SYM_EXPR} ? {_API_SYM_EXPR}.clearTurn({json.dumps(str(task_id))}) : null)",
            timeout=3.0,
        )
    except Exception:
        pass
