"""Contain a Windows command and all descendants in a kill-on-close job."""
import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

import win32api
import win32con
import win32event
import win32job


def _detect_project_venv(cwd=None, checkout=None):
    """Find a validated .venv/venv between cwd and checkout without crossing project bounds."""
    if not cwd or not checkout:
        return None
    try:
        cur = Path(cwd).resolve()
        root = Path(checkout).resolve()
    except OSError:
        return None
    if cur != root and root not in cur.parents:
        return None
    while True:
        for name in (".venv", "venv"):
            cand = cur / name
            if (cand / "pyvenv.cfg").is_file() and (cand / "Scripts" / "python.exe").is_file():
                return cand
        if cur == root or cur.parent == cur:
            break
        cur = cur.parent
    return None


def environment(cwd=None, checkout=None):
    keys = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP",
            "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
            "PROGRAMFILES(X86)", "PROGRAMW6432", "PSMODULEPATH", "HOMEDRIVE", "HOMEPATH")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    try:
        from .gembridge_ext.hub_diagnostics import merged_system_path
        fresh_path = merged_system_path()
        if fresh_path:
            env["PATH"] = fresh_path
    except Exception:
        pass
    venv_dir = _detect_project_venv(cwd, checkout)
    if venv_dir is not None and not env.get("VIRTUAL_ENV"):
        scripts_dir = str(venv_dir / "Scripts")
        cur_path = env.get("PATH", "")
        env["PATH"] = f"{scripts_dir}{os.pathsep}{cur_path}" if cur_path else scripts_dir
        env["VIRTUAL_ENV"] = str(venv_dir)
        env.pop("PYTHONHOME", None)
    return env | {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def supervisor_python():
    """Return an interpreter PowerShell waits for when it runs the job guard.

    pythonw.exe is a GUI-subsystem binary: PowerShell starts it and returns
    without waiting, so $LASTEXITCODE stays empty and the guard gives up with
    exit code 125 before any user command runs. The desktop app launches this
    package through pythonw.exe, so prefer the console interpreter next to it.
    """
    executable = sys.executable
    stem, extension = os.path.splitext(executable)
    if extension.casefold() == ".exe" and stem.casefold().endswith("w"):
        console = stem[:-1] + extension
        if os.path.isfile(console):
            return console
    return executable


def _resolve_powershell():
    for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMW6432")):
        if base:
            candidate = os.path.join(base, "PowerShell", "7", "pwsh.exe")
            if os.path.isfile(candidate):
                return candidate
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        winapps_pwsh = os.path.join(local_app, "Microsoft", "WindowsApps", "pwsh.exe")
        if os.path.isfile(winapps_pwsh):
            return winapps_pwsh
    search_path = os.environ.get("PATH")
    try:
        from .gembridge_ext.hub_diagnostics import merged_system_path
        merged = merged_system_path()
        if merged:
            search_path = merged
    except Exception:
        pass
    return shutil.which("pwsh", path=search_path) or shutil.which("powershell.exe", path=search_path)


def powershell_shell_flavor() -> str:
    """Return 'pwsh' if PowerShell 7+ is resolved, else 'powershell51'."""
    binary = _resolve_powershell()
    if binary and os.path.basename(binary).casefold() == "pwsh.exe":
        return "pwsh"
    return "powershell51"


_DIRECT_EXEC_META_CHARS = frozenset("|&;<>`$(){}[]*?~%!^@#\r\n")


def _try_parse_direct_exec_argv(command: str, *, cwd=None, env=None) -> list[str] | None:
    """Return resolved [exe, *args] for simple standalone .exe/.com commands, else None."""
    import shlex
    import shutil

    raw = str(command or "").strip()
    if not raw or any(ch in _DIRECT_EXEC_META_CHARS for ch in raw):
        return None
    try:
        tokens = shlex.split(raw, posix=False)
    except ValueError:
        return None
    if not tokens:
        return None
    cleaned: list[str] = []
    for tok in tokens:
        if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
            inner = tok[1:-1]
        else:
            inner = tok
        if '"' in inner or "'" in inner:
            return None
        cleaned.append(inner)
    exe_token = cleaned[0]
    if not exe_token:
        return None
    resolved: str | None = None
    if os.path.sep in exe_token or "/" in exe_token or exe_token.startswith("."):
        base = Path(cwd) if cwd else Path.cwd()
        cand = (base / exe_token).resolve() if not os.path.isabs(exe_token) else Path(exe_token)
        if cand.is_file():
            resolved = str(cand)
        elif not cand.suffix:
            for ext in (".exe", ".com"):
                c2 = cand.with_suffix(ext)
                if c2.is_file():
                    resolved = str(c2)
                    break
    else:
        search_path = (env or {}).get("PATH") if isinstance(env, dict) else None
        resolved = shutil.which(exe_token, path=search_path)
    if not resolved:
        return None
    if Path(resolved).suffix.casefold() not in (".exe", ".com"):
        return None
    return [resolved, *cleaned[1:]]


def direct_exec_job(command: str, *, cwd=None, env=None):
    """Bypass PowerShell startup for simple standalone .exe commands while keeping Job containment."""
    argv = _try_parse_direct_exec_argv(command, cwd=cwd, env=env)
    if not argv:
        return None
    name = "GeminiBridge-" + uuid.uuid4().hex
    stopping = win32event.CreateEvent(None, True, False, name + "-stopping")
    job = create_kill_on_close_job(name)
    shell_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "windows_shell.py")
    return PowerShellJob(job, stopping), [sys.executable, "-I", shell_script, name, *argv]


def powershell_job(command):
    binary = _resolve_powershell()
    if not binary:
        raise FileNotFoundError("PowerShell is required to run commands.")
    name = "GeminiBridge-" + uuid.uuid4().hex
    stopping = win32event.CreateEvent(None, True, False, name + "-stopping")
    python = supervisor_python().replace("'", "''")
    jobs_script = os.path.abspath(__file__).replace("'", "''")
    # Store execution aliases can start pwsh through a broker outside the
    # launcher's job. Enrol the interpreter identified by its own $PID first.
    payload = base64.b64encode(command.encode("utf-8")).decode("ascii")
    script = (
        f"& '{python}' -I '{jobs_script}' --join-shell {name} $PID\n"
        "if (!$? -or $LASTEXITCODE -ne 0) { [Console]::Error.WriteLine('Cannot supervise PowerShell.'); exit 125 }\n"
        "[Console]::InputEncoding = [Console]::OutputEncoding = $OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        f"$source = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}'))\n"
        "$LASTEXITCODE = 0\n"
        ". ([ScriptBlock]::Create($source))\n"
        "if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
        "if (!$?) { exit 1 }"
    )
    argv = [binary, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script]
    if os.path.basename(binary).casefold() == "pwsh.exe":
        # A Store shell can start in a different job hierarchy from its launcher.
        # Assign the shell at creation and keep its descendants in that tree.
        job = create_kill_on_close_job(name)
        shell_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "windows_shell.py")
        return PowerShellJob(job, stopping), [
            sys.executable, "-I", shell_script, name, *argv,
        ]
    job, wrapped = contained(argv, name)
    return PowerShellJob(job, stopping), wrapped


class PowerShellJob:
    def __init__(self, job, stopping):
        self.job = job
        self.stopping = stopping

    def terminate(self):
        # Close admission before termination, including during broker startup.
        win32event.SetEvent(self.stopping)
        win32job.TerminateJobObject(self.job, 1)

    def active_processes(self):
        info = win32job.QueryInformationJobObject(self.job, win32job.JobObjectBasicAccountingInformation)
        return info["ActiveProcesses"]

    def close(self):
        self.job.Close()
        self.stopping.Close()


def join_shell(name, pid):
    job = win32job.OpenJobObject(win32job.JOB_OBJECT_ASSIGN_PROCESS | win32job.JOB_OBJECT_QUERY, False, name)
    gate = win32event.OpenEvent(win32con.SYNCHRONIZE, False, name + "-stopping")
    process = win32api.OpenProcess(
        win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE | win32con.PROCESS_QUERY_INFORMATION, False, pid
    )
    try:
        if not win32job.IsProcessInJob(process, job):
            win32job.AssignProcessToJobObject(job, process)
        if not win32job.IsProcessInJob(process, job) or win32event.WaitForSingleObject(gate, 0) != win32event.WAIT_TIMEOUT:
            raise RuntimeError("PowerShell job is stopping or membership could not be verified.")
    finally:
        process.Close()
        gate.Close()
        job.Close()


def create_kill_on_close_job(name):
    job = win32job.CreateJobObject(None, name)
    info_class = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, info_class)
    limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, info_class, limits)
    return job


def contained(argv, name=None):
    name = name or "GeminiBridge-" + uuid.uuid4().hex
    job = create_kill_on_close_job(name)
    # This trusted child joins the job before it starts any user code. If the
    # parent closes its handle during startup, opening the job fails closed.
    # Invoke this exact script path under -I so PYTHONPATH-launched checkouts
    # never fall back to a stale site-packages copy without CREATE_NO_WINDOW.
    return job, [sys.executable, "-I", os.path.abspath(__file__), name, *argv]


if __name__ == "__main__":
    if sys.argv[1] == "--join-shell":
        join_shell(sys.argv[2], int(sys.argv[3]))
        sys.exit(0)
    handle = win32job.OpenJobObject(win32job.JOB_OBJECT_ASSIGN_PROCESS, False, sys.argv[1])
    win32job.AssignProcessToJobObject(handle, win32api.GetCurrentProcess())
    handle.Close()
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE
    sys.exit(
        subprocess.call(
            sys.argv[2:],
            startupinfo=startupinfo,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    )
