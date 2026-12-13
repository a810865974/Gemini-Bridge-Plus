"""Windowless Windows launcher for Gemini Bridge Plus (avoids PowerShell console flash)."""
from __future__ import annotations

import os
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
STATE_DIR = pathlib.Path(os.environ.get("LOCALAPPDATA") or pathlib.Path.home()) / "GeminiBridgePlusState"

os.environ["GEMINI_BRIDGE_STATE_DIR"] = str(STATE_DIR)
os.environ["PYTHONPATH"] = str(BACKEND_DIR)
os.environ["GEMINI_BRIDGE_LAUNCH_SCRIPT"] = str(pathlib.Path(__file__).resolve())
os.chdir(REPO_ROOT)
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from gemini_bridge.cli import main

if __name__ == "__main__":
    sys.argv = ["gemini_bridge.cli", "app", *sys.argv[1:]]
    raise SystemExit(main())
