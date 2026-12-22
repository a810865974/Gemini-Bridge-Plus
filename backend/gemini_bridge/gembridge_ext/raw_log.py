"""Per-job output capture. Keep stream bytes separate until atomic publication."""
import codecs
from contextvars import ContextVar
import logging
from pathlib import Path
import tempfile
import time
import uuid

from ..settings import state_dir

current_log = ContextVar("bridge_raw_log", default=None)


class RawLog:
    def __init__(self, directory=None):
        self.directory = directory
        self.streams = {}
        self.size = self.lines = 0
        self.failed = False
        self.closed = False
        self.path = None

    def write(self, data, stderr=False):
        if self.closed or self.failed or not data:
            return
        try:
            if self.directory is None:
                self.directory = state_dir() / "cmd_logs"
            if stderr not in self.streams:
                self.directory.mkdir(parents=True, exist_ok=True)
                self.streams[stderr] = tempfile.SpooledTemporaryFile(max_size=4000, dir=self.directory)
            chunk = data.encode("utf-8", "replace") if isinstance(data, str) else data
            self.streams[stderr].write(chunk)
            self.size += len(chunk)
            self.lines += chunk.count(b"\n")
        except OSError:
            self.failed = True
            logging.exception("Unable to spool job log")

    def finish(self, threshold=4000):
        if self.closed:
            return self.path
        self.closed = True
        tmp = None
        try:
            if self.failed or not self.size or self.size < threshold:
                return None
            now = time.time()
            for old in self.directory.glob("cmd_*.log"):
                try:
                    if old.stat().st_mtime < now - 86400:
                        old.unlink(missing_ok=True)
                except OSError:
                    pass
            name = f"cmd_{int(now * 1000)}_{uuid.uuid4().hex}.log"
            target = self.directory / name
            tmp = target.with_suffix(".part")
            with tmp.open("xb") as out:
                if __import__("os").name != "nt":
                    tmp.chmod(0o600)
                from .redactor import max_secret_length, redact_text, safe_stream_cut

                state_root = self.directory.parent if self.directory else None
                overlap = max(4096, max_secret_length(state_root) + 512)
                for err, src in sorted(self.streams.items()):
                    header = b"=== STDERR ===\n" if err else b"=== STDOUT ===\n"
                    if out.tell():
                        header = b"\n\n" + header
                    out.write(header)
                    self.lines += header.count(b"\n")
                    src.seek(0)
                    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                    carry = ""
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        buf = carry + decoder.decode(chunk, final=False)
                        if len(buf) > overlap:
                            limit = len(buf) - overlap
                            nl = buf.rfind("\n", 0, limit)
                            cut = (nl + 1) if nl >= 0 else limit
                            cut = safe_stream_cut(buf, cut, state_dir=state_root)
                            if cut > 0 and "-----BEGIN" in buf[:cut]:
                                begin_pos = buf[:cut].rfind("-----BEGIN")
                                end_pos = buf[:cut].rfind("-----END")
                                if begin_pos > end_pos and (len(buf) - begin_pos) <= 65536:
                                    cut = begin_pos
                            if cut > 0:
                                out.write(redact_text(buf[:cut], state_dir=state_root).encode("utf-8"))
                                carry = buf[cut:]
                            else:
                                carry = buf
                        else:
                            carry = buf
                    tail = carry + decoder.decode(b"", final=True)
                    if tail:
                        out.write(redact_text(tail, state_dir=state_root).encode("utf-8"))
            tmp.replace(target)
            self.path = str(target)
            self.lines += 1
        except OSError:
            self.failed = True
            logging.exception("Unable to publish job log")
        finally:
            for src in self.streams.values():
                try:
                    src.close()
                except OSError:
                    logging.exception("Unable to close job log")
            if tmp and not self.path:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
        return self.path


def read_tail(path, cap):
    # Four UTF-8 bytes per character plus a guard for a split leading code point.
    with Path(path).open("rb") as src:
        size = src.seek(0, 2)
        start = max(0, size - (cap + 2) * 4)
        src.seek(start)
        text = src.read(size - start).decode("utf-8", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text[-cap:], bool(start or len(text) > cap)
