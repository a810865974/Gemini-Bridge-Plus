"""Windowless Windows launcher for Gemini Bridge Plus (avoids PowerShell console flash)."""
from __future__ import annotations

import os
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
STATE_DIR = pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home()) / "GeminiBridgePlusState"

os.environ["GEMINI_BRIDGE_STATE_DIR"] = str(STATE_DIR)
os.environ["GEMINI_BRIDGE_LAUNCH_SCRIPT"] = str(pathlib.Path(__file__).resolve())
os.chdir(REPO_ROOT)

# Prefer the installed venv\site-packages copy so Path(__file__).parent stays
# isolated from the repo's backend/gemini_bridge source tree (avoiding self-guard blocks).
_backend_resolved = BACKEND_DIR.resolve()
if os.environ.get("PYTHONPATH"):
    _py_parts = [
        p for p in os.environ["PYTHONPATH"].split(os.pathsep)
        if p and pathlib.Path(p).resolve() != _backend_resolved
    ]
    if _py_parts:
        os.environ["PYTHONPATH"] = os.pathsep.join(_py_parts)
    else:
        os.environ.pop("PYTHONPATH", None)
sys.path[:] = [
    p for p in sys.path
    if not p or pathlib.Path(p).resolve() != _backend_resolved
]

try:
    from gemini_bridge.cli import main
except ImportError:
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    from gemini_bridge.cli import main

if __name__ == "__main__":
    sys.argv = ["gemini_bridge.cli", "app", *sys.argv[1:]]
    raise SystemExit(main())
