from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError,
    RefreshToken, RegistrationError, TokenError, construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.responses import HTMLResponse, RedirectResponse


SCOPE = "mcp"
TICKET = re.compile(r"(?:[A-Za-z0-9_-]{32}|[0-9a-f]{48})")
TRANSFER_TICKET = re.compile(r"[A-Za-z0-9_-]{32,128}")
PROTECTED_CALLBACKS = {
    "oauth-redirect.googleusercontent.com",
    "oauth-redirect-sandbox.googleusercontent.com",
    "oauth-redirect-test.googleusercontent.com",
}


def is_google_callback(uri):
    u = urlsplit(str(uri))
    return (
        u.scheme == "https" and u.netloc in PROTECTED_CALLBACKS
        and u.path.startswith(("/r/", "/a/")) and not u.fragment
    )


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def secret_connection_id(secret: str) -> str:
    """为 256 位私密网址模式派生稳定的本地连接 ID。"""
    return "link-" + digest("secret-url/" + secret)[:32]


def ensure_secret_url_token(directory, *, rotate: bool = False) -> str:
    """读取或生成（可选轮换）保存在本机状态目录的 256 位私密网址密钥。"""
    from .settings import read_json, write_json

    path = directory / "secret_url.json"
    if not rotate:
        existing = read_json(path, {})
        token = existing.get("token") if isinstance(existing, dict) else None
        if isinstance(token, str) and len(token) >= 32:
            return token
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    write_json(path, {"token": token, "createdAt": int(time.time())})
    return token


_AUTH_SCHEMA_LOCK = threading.Lock()
_AUTH_SCHEMA_CACHE: dict[tuple[str, int], int] = {}


def _auth_file_key(path) -> tuple[str, int] | None:
    raw = str(path or "")
    if not raw or raw == ":memory:" or raw.startswith("file:"):
        return None
    try:
        resolved = Path(raw).resolve()
        st = os.stat(resolved)
    except OSError:
        return None
    if st.st_size <= 0:
        return None
    return (str(resolved), int(st.st_ino))


def _is_sqlite_busy(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


class OwnerAuth:
    def __init__(self, database, issuer, scope_hint, *, extra_connections=None):
        self.database = database
        self.issuer = issuer
        self.resource = issuer + "/mcp"
        self.scope_hint = scope_hint
        self.ticket_binding = None
        self.extra_connections = dict(extra_connections or {})
        self._ensure_schema()

    def db(self, *, readonly: bool = False):
        conn = sqlite3.connect(self.database, timeout=5)
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
        if readonly:
            conn.execute("PRAGMA query_only=ON")
        return conn

    def _is_schema_current(self, key: tuple[str, int] | None) -> bool:
        if key is None:
            return False
        cached_ver = _AUTH_SCHEMA_CACHE.get(key)
        if cached_ver is None:
            return False
        try:
            with closing(self.db(readonly=True)) as conn:
                cur_ver = int(conn.execute("PRAGMA schema_version").fetchone()[0] or 0)
            return cur_ver > 0 and cur_ver == cached_ver
        except sqlite3.Error:
            return False

    def _ensure_schema(self) -> None:
        for attempt in range(25):
            try:
                self._ensure_schema_once()
                return
            except sqlite3.OperationalError as exc:
                if not _is_sqlite_busy(exc) or attempt == 24:
                    raise
                time.sleep(min(0.01 * (attempt + 1), 0.1))

    def _ensure_schema_once(self) -> None:
        key = _auth_file_key(self.database)
        if self._is_schema_current(key):
            return
        with _AUTH_SCHEMA_LOCK:
            key = _auth_file_key(self.database)
            if self._is_schema_current(key):
                return
            with closing(self.db(readonly=False)) as conn:
                mode = conn.execute("PRAGMA journal_mode").fetchone()
                if not mode or mode[0].lower() != "wal":
                    conn.execute("PRAGMA journal_mode=WAL")
                with conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("""CREATE TABLE IF NOT EXISTS records(
                        kind TEXT, k TEXT, client TEXT, expiry INTEGER, data TEXT,
                        PRIMARY KEY(kind,k))""")
                schema_ver = int(conn.execute("PRAGMA schema_version").fetchone()[0] or 0)
            new_key = _auth_file_key(self.database)
            if new_key is not None and schema_ver > 0:
                _AUTH_SCHEMA_CACHE[new_key] = schema_ver

    @contextmanager
    def tx(self):
        with closing(self.db(readonly=False)) as db, db:
            yield db

    @contextmanager
    def read_db(self):
        with closing(self.db(readonly=True)) as db:
            db.execute("BEGIN")
            try:
                yield db
            finally:
                try:
                    db.rollback()
                except sqlite3.Error:
                    pass

    @staticmethod
    def put(db, kind, key, client, ttl, data):
        db.execute("INSERT OR REPLACE INTO records VALUES (?,?,?,?,?)",
                   (kind, key, client, int(time.time()) + ttl, data))

    @staticmethod
    def get(db, kind, key):
        return db.execute("SELECT data FROM records WHERE kind=? AND k=? AND expiry>?",
                          (kind, key, int(time.time()))).fetchone()

    async def register_client(self, info):
        if not info.redirect_uris or not all(self.is_allowed_callback(uri) for uri in info.redirect_uris):
            raise RegistrationError("invalid_redirect_uri", "OAuth redirect is not permitted.")
        if info.client_id is None:
            raise RegistrationError("invalid_client_metadata")
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM records WHERE expiry<=?", (int(time.time()),))
            if db.execute("SELECT count(*) FROM records WHERE kind='client'").fetchone()[0] >= 256:
                raise RegistrationError("invalid_client_metadata", "Client registration limit reached.")
            self.put(db, "client", info.client_id, info.client_id, 365 * 86400, info.model_dump_json())

    async def get_client(self, client_id):
        with self.read_db() as db:
            row = self.get(db, "client", client_id)
        return OAuthClientInformationFull.model_validate_json(row[0]) if row else None

    async def authorize(self, client, params: AuthorizationParams):
        if not self.is_allowed_callback(params.redirect_uri) or params.resource not in (None, self.resource):
            raise AuthorizeError("invalid_request", "Invalid OAuth callback or MCP resource.")
        if params.scopes and set(params.scopes) != {SCOPE}:
            raise AuthorizeError("invalid_scope")
        ticket = secrets.token_hex(24)
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM records WHERE expiry<=?", (int(time.time()),))
            if db.execute("SELECT count(*) FROM records WHERE kind='pending'").fetchone()[0] >= 64:
                raise AuthorizeError("temporarily_unavailable")
            self.put(db, "pending", digest(ticket), client.client_id, 600,
                     json.dumps([client.client_id, params.model_dump(mode="json"), False]))
        return self.issuer + "/owner/" + ticket

    def is_allowed_callback(self, uri):
        return is_google_callback(uri)

    def approve(self, ticket):
        if not TICKET.fullmatch(ticket):
            return False
        key = digest(ticket)
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.get(db, "pending", key)
            if not row:
                return False
            client, params, _ = json.loads(row[0])
            ttl = 180
            self.put(db, "pending", key, client, ttl, json.dumps([client, params, True]))
        return True

    async def owner_page(self, request):
        ticket = request.path_params["ticket"]
        headers = {
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
        }
        if not TICKET.fullmatch(ticket):
            return HTMLResponse("Invalid request.", 404, headers)
        key = digest(ticket)
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.get(db, "pending", key)
            if not row:
                return HTMLResponse("Request expired or already used.", 404, headers)
            client_id, values, approved = json.loads(row[0])
            if approved and request.query_params.get("continue") == "1":
                params = AuthorizationParams.model_validate(values)
                db.execute("DELETE FROM records WHERE kind='pending' AND k=?", (key,))
                plain = secrets.token_urlsafe(32)
                code_ttl = 180
                code = AuthorizationCode(
                    code=digest(plain), scopes=[SCOPE], expires_at=time.time() + code_ttl,
                    client_id=client_id, code_challenge=params.code_challenge,
                    redirect_uri=params.redirect_uri,
                    redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                    resource=params.resource, subject="bridge-owner",
                )
                self.put(db, "code", code.code, client_id, code_ttl, code.model_dump_json())
                return RedirectResponse(
                    construct_redirect_uri(str(params.redirect_uri), code=plain, state=params.state),
                    status_code=302, headers=headers,
                )
            if approved:
                return HTMLResponse(
                    '<!doctype html><title>Gemini Bridge — approved</title>'
                    '<meta charset="utf-8"><h1>Approved on this computer</h1>'
                    '<p><a href="?continue=1">Continue to application</a></p>',
                    headers=headers,
                )
        return HTMLResponse(
            '<!doctype html><title>Gemini Bridge — owner approval</title>'
            '<meta charset="utf-8"><meta http-equiv="refresh" content="4">'
            '<h1>Waiting for approval on your computer</h1>'
            f'<p>Access: {self.scope_hint}</p><p>One-time request code: <code>{ticket}</code></p>'
            '<p>Nothing is authorized until the local owner approves this code.</p>',
            headers=headers,
        )

    async def load_authorization_code(self, client, authorization_code):
        with self.read_db() as db:
            row = self.get(db, "code", digest(authorization_code))
        code = AuthorizationCode.model_validate_json(row[0]) if row else None
        return code if code and code.client_id == client.client_id and code.resource in (None, self.resource) else None

    def issue(self, db, client_id, refresh=None):
        now = int(time.time())
        refresh = refresh or secrets.token_urlsafe(36)
        access = secrets.token_urlsafe(36)
        subject = self.connection_id(digest(refresh))
        rt = RefreshToken(token=digest(refresh), client_id=client_id, scopes=[SCOPE],
                          expires_at=now + 90 * 86400, resource=self.resource, subject=subject)
        at = AccessToken(token=digest(access), client_id=client_id, scopes=[SCOPE],
                         expires_at=now + 1800, resource=self.resource, subject=subject)
        self.put(db, "refresh", rt.token, client_id, 90 * 86400, rt.model_dump_json())
        self.put(db, "access", at.token, client_id, 1800, at.model_dump_json())
        return OAuthToken(access_token=access, refresh_token=refresh, expires_in=1800, scope=SCOPE)

    async def exchange_authorization_code(self, client, authorization_code):
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("DELETE FROM records WHERE kind='code' AND k=? AND expiry>?",
                                (authorization_code.code, int(time.time())))
            if not cursor.rowcount:
                raise TokenError("invalid_grant")
            return self.issue(db, client.client_id)

    async def load_refresh_token(self, client, refresh_token):
        with self.read_db() as db:
            row = self.get(db, "refresh", digest(refresh_token))
        token = RefreshToken.model_validate_json(row[0]) if row else None
        if token and token.client_id == client.client_id and str(token.resource) == self.resource:
            return token.model_copy(update={"token": refresh_token})

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        if scopes and set(scopes) != {SCOPE}:
            raise TokenError("invalid_scope")
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.get(db, "refresh", digest(refresh_token.token)):
                raise TokenError("invalid_grant")
            db.execute("DELETE FROM records WHERE expiry<=?", (int(time.time()),))
            # Google Persistent Linking requires returning the same refresh token.
            return self.issue(db, client.client_id, refresh_token.token)

    def connection_id(self, refresh_key):
        # Each owner-approved link has its own refresh grant, including multiple links of one OAuth client.
        return "link-" + digest(self.issuer + "/" + refresh_key)[:32]

    def connections(self):
        with self.read_db() as db:
            rows = db.execute("""SELECT k FROM records WHERE kind='refresh' AND expiry>? AND json_extract(data,'$.resource')=?""",
                              (time.time(), self.resource)).fetchall()
        result = dict(self.extra_connections)
        for (key,) in rows:
            cid = self.connection_id(key)
            result[cid] = "Gemini · " + cid[-8:]
        return result

    async def load_access_token(self, token):
        with self.read_db() as db:
            row = self.get(db, "access", digest(token))
        access = AccessToken.model_validate_json(row[0]) if row else None
        return access if access and str(access.resource) == self.resource else None

    async def revoke_token(self, token):
        subject = getattr(token, "subject", None)
        raw_token = getattr(token, "token", None)
        keys = tuple(
            dict.fromkeys(
                k for k in (raw_token, digest(raw_token) if isinstance(raw_token, str) else None) if k
            )
        )
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            if isinstance(token, AccessToken):
                if keys:
                    placeholders = ",".join("?" for _ in keys)
                    db.execute(
                        f"DELETE FROM records WHERE client=? AND kind='access' AND k IN ({placeholders})",
                        (token.client_id, *keys),
                    )
                elif subject:
                    db.execute(
                        "DELETE FROM records WHERE client=? AND kind='access' AND json_extract(data,'$.subject')=?",
                        (token.client_id, subject),
                    )
                return
            if subject:
                db.execute(
                    "DELETE FROM records WHERE client=? AND kind IN ('access','refresh') "
                    "AND json_extract(data,'$.subject')=?",
                    (token.client_id, subject),
                )
            if keys:
                placeholders = ",".join("?" for _ in keys)
                db.execute(
                    f"DELETE FROM records WHERE client=? AND kind='refresh' AND k IN ({placeholders})",
                    (token.client_id, *keys),
                )

    def purge_expired(self) -> int:
        """Delete expired records from SQLite and return removed row count."""
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("DELETE FROM records WHERE expiry<=?", (int(time.time()),))
            return cursor.rowcount

    def _create_ticket(self, kind: str, payload: dict, ttl_seconds: int) -> str:
        if self.ticket_binding:
            payload["binding"] = self.ticket_binding(payload["path"])
        ticket = secrets.token_urlsafe(32)
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM records WHERE expiry<=?", (int(time.time()),))
            if db.execute("SELECT count(*) FROM records WHERE kind=?", (kind,)).fetchone()[0] >= 64:
                raise RuntimeError(f"Too many pending {kind} URLs; try again later.")
            self.put(db, kind, digest(ticket), kind, ttl_seconds, json.dumps(payload))
        return ticket

    def _consume_ticket(self, kind: str, ticket: str) -> dict | None:
        if not TRANSFER_TICKET.fullmatch(ticket):
            return None
        return self._consume_key(kind, digest(ticket))

    def _consume_key(self, kind, key):
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.get(db, kind, key)
            if not row:
                return None
            payload = json.loads(row[0])
            remaining = int(payload.get("remaining_uses", 1) or 1)
            if remaining > 1:
                payload["remaining_uses"] = remaining - 1
                db.execute(
                    "UPDATE records SET data=? WHERE kind=? AND k=?",
                    (json.dumps(payload), kind, key),
                )
            else:
                db.execute("DELETE FROM records WHERE kind=? AND k=?", (kind, key))
        return payload

    def create_upload_ticket(self, path: str, overwrite: bool, ttl_seconds: int) -> str:
        """Issue a one-time upload ticket bound to a validated target path."""
        return self._create_ticket("upload", {"path": path, "overwrite": overwrite}, ttl_seconds)

    def consume_upload_ticket(self, ticket: str) -> dict | None:
        """Atomically consume a one-time upload ticket and return its target metadata."""
        return self._consume_ticket("upload", ticket)

    def create_download_ticket(self, path: str, ttl_seconds: int, *, max_uses: int = 1) -> str:
        """Issue a download ticket bound to a validated source file (default one-time, optionally multi-use)."""
        payload: dict[str, object] = {"path": path}
        uses = max(1, int(max_uses))
        if uses > 1:
            payload["remaining_uses"] = uses
        return self._create_ticket("download", payload, ttl_seconds)

    def consume_download_ticket(self, ticket: str) -> dict | None:
        """Atomically consume a one-time download ticket and return its file metadata."""
        return self._consume_ticket("download", ticket)
