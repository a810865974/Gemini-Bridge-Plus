"""Multi-Engine Collaboration Package."""
from __future__ import annotations
import importlib
for _m in ("common","config","prompt_hygiene","git_baseline","codex_rpc","agy_runner","agy_acp","quota","manager"):
    _mod = importlib.import_module(f".{_m}", __name__)
    for _k, _v in vars(_mod).items():
        if not _k.startswith("__"):
            globals()[_k] = _v
del importlib, _m, _mod, _k, _v
