"""Authenticated MCP over loopback. Browser approval decisions use the native host."""
import asyncio
import contextlib
import hmac
import logging
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import PlainTextResponse

from .file_cards import FILE_CARD_INSTRUCTIONS, FileCards
from .workspace_admin import WorkspaceAdmin
from .settings import write_json
from .command_runtime import register_commands
from .files import add_file_tools, make_download_handler, make_upload_handler
from .git_tools import add_git_tools
from .local_runtime import reap_dead_dirs
from .owner_auth import OwnerAuth, SCOPE, ensure_secret_url_token, secret_connection_id
from .permission_engine import Permissions, ProtectedMCP, secret_url_subject
from .plugins import PluginContext
from .power_tools import add_power_tools
from .project_edit import add_edit_tools
from .project_registry import Projects
from .project_tasks import add_task_tools
from .project_trash import add_trash
from .project_tree import add_search


_WINDOWS_SCREENSHOT_INSTRUCTIONS = (
    "In Windows PowerShell 5.1 commands (`run_command`), avoid `&&` and `||` (use `;` with `$LASTEXITCODE` checks or separate `run_command` calls). "
    "Use list_windows to discover exact visible Windows window titles before calling window_screenshot. "
    "window_screenshot returns file metadata. To view the capture, pass its screenshot_path directly to read_image. "
    "Do not copy the file into the project. Do not infer image content from metadata. "
)


_COLLAB_BEST_PRACTICES = (
    "\n\n【LocalPilot 高效协作约定】"
    "1) 先摸清再派发：优先用 `project_inspect`（支持 `list_dirs`/`search_query`/`grep_queries`/`outline_files`/`read_symbols`/`read_items`）定位目标文件与精确行号，再派给子模型并务必同时传 `target_files` 与 `anchors`（大文件切忌只传文件名，减少子模型反复 `read_file` 往返）；"
    "热缓存复用 `conversation_id` 建议控制在 2～3 轮内（单会话上下文超过 ~350K～400K 或完成一轮大改码后，下一批大活直接新开会话并携带契约摘要与 `anchors`，避免触发压缩重读）；"
    "单点小改由主模型直接完成，大范围重构/复杂排错/评审再派子模型；多文件读写优先批量工具（`project_inspect`/`patch_project_files`）。"
    "2) 本地验证与人工交接：子模型沙箱内不拉起 GUI 浏览器，改完由主模型在本机验证；若子模型要求的测试项主模型无法自动覆盖，"
    "先尝试替代本地手段，仍无法覆盖时直接结束本轮，明确告知用户需手动测试的步骤与所需实测结果。"
    "3) 公用轮次上限：自动回传修复与多模型讨论共用用户配置的轮次上限（见返回 `notes` 进度），达上限或需人工决策即收口。"
    "4) 三人讨论（Gemini + Codex + AGY）：默认仅在用户明确要求时开启（疑难或高风险分歧可先建议、获批再开），全程只读（`agent_consult`），定案后再由单模型改代码。"
    "第 1 轮先给主模型独立建议（传 `moderator_take`，不剧透给子模型）并并行盲审 Codex 与 AGY；"
    "第 2 轮起将三方观点打包放进 `relay_context` 并行发给两模型互评（`prompt` 只写简短本轮焦点，界面自动隐藏传话上下文）；"
    "达成共识或出现明显优胜解时直接拍板结束，剩余为主观权衡或达上限时收敛 2 个核心方案交由用户拍板。"
    "5) 大任务拆分与文件联动：≤8 个文件单轮完成（单批改码尽量控制在 5～8 个文件以内以防输出 Token 暴涨）；10～25 个文件或跨前后端重构优先按依赖层级拆 2 轮"
    "（超过 25 个文件按每批 10～15 个文件拆 2～3 批，每批可独立过测）；"
    "有方向性联动时第 1 轮先改上游并产出契约摘要，第 2 轮带契约改下游；双向紧耦合文件同轮一起改不硬拆。"
    "6) 引擎分工（AGY vs GPT/Codex）：AGY 适合全仓体检/盲审与吃大上下文的跨前后端大面积联动改码，改完务必本地跑单测兜底核对签名与测试夹具，且避免往肥会话硬塞 10+ 文件超大单耗尽 5h 额度；"
    "GPT/Codex 适合核心风控/权限逻辑、疑难并发/状态机排错、精细单测补齐与严格边界重构，一次过率高、守规矩。"
)


def server_instructions(platform: str | None = None) -> str:
    """按运行平台拼接全局 MCP 指令，仅在 Windows 下附带窗口截图说明。"""
    target_platform = sys.platform if platform is None else platform
    windows_hint = _WINDOWS_SCREENSHOT_INSTRUCTIONS if target_platform == "win32" else ""
    return (
        "Gemini Bridge connects to the user's local projects, local code, files, Git repos, and owner-approved commands "
        "(访问本机项目目录、本地代码/文件/Git 与命令). For any local code/file/repo/command task, ALWAYS prefer these MCP tools over a cloud sandbox. "
        "Start with `file_access_scope` for active checkout, registered projects, Git status, and tasks. "
        "Read & explore via `project_inspect` (`list_dirs`/`search_query`/`grep_queries`/`outline_files`/`read_symbols`/`read_items`) as the primary single-call path; "
        "use `read_file` for byte-range/base64/binary/large files and `list_directory` when byte sizes, pagination, symlinks, or ignored dirs are needed; "
        "edit via `apply_patch`/`write_file` (or batch with `patch_project_files`/`write_project_files`). "
        "Use `parse_doc` for `.pdf`/`.docx`/`.xlsx`/`.pptx`, `git_read` for read-only Git, `git_ship` for add+commit+push, `git_exec` for other Git operations (pull/switch/merge/tag), and `run_command`/`run_task` for commands. "
        "If `status=\"pending\"`, ask the user to confirm in Gemini Bridge and check `approval_status` with the request ID. "
        f"{windows_hint}"
        "Outside Gemini web chat, cite local paths in inline backticks (e.g. `D:\\path\\to\\file`, not `file://`) so the user can reveal them in their file manager.\n\n"
        f"{FILE_CARD_INSTRUCTIONS}\n\n"
        "仅在执行用户当前任务需要时调用本机工具。不要为了等待用户插话、维持会话或监视状态而建立长时间等待，"
        "也不要周期性轮询工具。任务完成后停止调用；用户提出新需求时再继续工作。"
        "用户插话先保存在本机，等下一次正常调用工具时随结果返回。\n\n"
        "不要单独发一轮仅调用 `ctl_report`/`ctl_todo`（应与实质读写工具同回合并发）。"
        "支持 compact_result 的工具优先传 true 获取无损精简结果。agent_job_status 首次传 preview_version=''，后续传上次返回值复用 unchanged 字段。"
        "顶级 `_owner_messages` 按 `from` 区分：`owner` 为用户新指令（含 `interrupted_by_owner: true` 表示已叫停，请优先响应），其余为本机脚本回执。"
        "不得通过本机命令主动调用其他自主 AI Agent。"
        "聊天提供「会话编号」（如 GB-XXXX-XXXX-XXXX）后，每次调用均须原样传 `session_id`；若缺凭证，请用户点「填入凭证」后重试。"
        f"{_COLLAB_BEST_PRACTICES}"
    )


SERVER_INSTRUCTIONS = server_instructions()


class _StatelessGetRejectMiddleware:
    """按 MCP Streamable HTTP 规范：无状态端点不提供 GET SSE 推送流，0ms 立即返回 405，避免 300s 幽灵挂起连接。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") == "GET":
            path = scope.get("path", "")
            if path == "/mcp" or path.startswith("/mcp/"):
                resp = PlainTextResponse(
                    "Method Not Allowed: stateless MCP endpoint does not offer a GET SSE stream.",
                    status_code=405,
                    headers={"Allow": "POST, DELETE", "Cache-Control": "no-store"},
                )
                return await resp(scope, receive, send)
        return await self.app(scope, receive, send)


class _SecretUrlAuthMiddleware(BaseHTTPMiddleware):
    """在 secret-url 模式下以常量时间校验路径中的 256 位密钥并绑定连接上下文。"""

    def __init__(self, app, *, secret: str, connection_id: str):
        super().__init__(app)
        self._secret = secret
        self._connection_id = connection_id
        self._prefix = "/mcp/"

    async def dispatch(self, request, call_next):
        path = request.url.path
        if path == "/mcp" or path == "/mcp/":
            return PlainTextResponse("Not found.", status_code=404, headers={"Cache-Control": "no-store"})
        if path.startswith(self._prefix):
            rest = path[len(self._prefix):]
            if rest.endswith("/"):
                rest = rest[:-1]
            if "/" in rest or not hmac.compare_digest(rest, self._secret):
                return PlainTextResponse("Not found.", status_code=404, headers={"Cache-Control": "no-store"})
            ctx_token = secret_url_subject.set(self._connection_id)
            try:
                return await call_next(request)
            finally:
                secret_url_subject.reset(ctx_token)
        return await call_next(request)


def build_app(
    state, port, origin, *, power=False, plugins=None, nonce, auth_mode="oauth", secret_token=None,
    approval_wait=None,
):
    if auth_mode not in ("oauth", "secret-url"):
        raise ValueError(f"Unsupported auth_mode: {auth_mode!r}")
    root = None if sys.platform == "win32" else Path("/")
    projects = Projects(state / "projects.json", root, state)
    secret_cid = None
    active_secret = None
    instructions = server_instructions()
    if auth_mode == "secret-url":
        active_secret = secret_token or ensure_secret_url_token(state)
        secret_cid = secret_connection_id(active_secret)
        auth = OwnerAuth(
            state / "owner.sqlite3",
            origin,
            "registered project permissions",
            extra_connections={secret_cid: f"Gemini 客户端 · {secret_cid[-8:]}"},
        )
        mcp = ProtectedMCP(
            "Gemini Bridge",
            instructions=instructions,
            stateless_http=True,
            json_response=True,
            streamable_http_path=f"/mcp/{active_secret}",
            transport_security=TransportSecuritySettings(
                allowed_hosts=[urlsplit(origin).netloc, f"127.0.0.1:{port}"],
                allowed_origins=[origin, "https://gemini.google.com"],
            ),
        )
    else:
        auth = OwnerAuth(state / "owner.sqlite3", origin, "registered project permissions")
        mcp = ProtectedMCP(
            "Gemini Bridge",
            instructions=instructions,
            stateless_http=True,
            json_response=True,
            auth_server_provider=auth,
            auth=AuthSettings(
                issuer_url=origin,
                resource_server_url=origin + "/mcp",
                client_registration_options=ClientRegistrationOptions(
                    enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE],
                    client_secret_expiry_seconds=365 * 86400,
                ),
                revocation_options=RevocationOptions(enabled=True),
                required_scopes=[SCOPE],
                validate_token_resource=True,
            ),
            transport_security=TransportSecuritySettings(
                allowed_hosts=[urlsplit(origin).netloc, f"127.0.0.1:{port}"],
                allowed_origins=[origin, "https://gemini.google.com"],
            ),
        )
    add_file_tools(mcp, root, state, origin, auth.create_upload_ticket, auth.create_download_ticket, projects=projects)
    add_edit_tools(mcp, projects)
    add_search(mcp, projects)
    add_trash(mcp, projects)
    tasks = add_task_tools(mcp, projects, state)
    add_git_tools(mcp, root, state, projects)
    extensions = PluginContext(mcp, projects, state, auth)
    register_commands(extensions)
    from .gembridge_ext.hub_bridge import register_extensions as _register_gembridge_ext

    _register_gembridge_ext(extensions, state)
    if sys.platform == "win32":
        from .window_screenshot import register_window_screenshot

        register_window_screenshot(extensions)
    extensions.capabilities["command"] = True
    extensions.capabilities["sessionTickets"] = True
    extensions.capabilities["sessionModes"] = True
    extensions.capabilities["sessionProjects"] = True
    extensions.load(plugins)
    permissions = Permissions(
        mcp, projects, auth, state / "control.sqlite3", extensions, approval_wait=approval_wait
    )
    permissions.file_cards = FileCards(permissions.store, origin)
    if power:
        if not sys.platform.startswith("linux"):
            raise ValueError("Power control requires Linux logind.")
        add_power_tools(mcp, grant=permissions.power_grant)
    if auth_mode == "oauth":
        mcp.custom_route("/owner/{ticket}", methods=["GET"])(auth.owner_page)
    mcp.custom_route("/upload/{ticket}", methods=["PUT", "POST"])(
        make_upload_handler(auth.consume_upload_ticket, get_path=projects.guard, authorize=permissions.verify_ticket)
    )
    mcp.custom_route("/download/{ticket}", methods=["GET"])(
        make_download_handler(auth.consume_download_ticket, authorize=permissions.verify_ticket)
    )

    @mcp.custom_route("/healthz", methods=["GET"])
    async def health(request):
        # The native host reads this nonce from state readable by the local owner only.
        check = request.headers.get("x-gemini-bridge-check") or ""
        if not hmac.compare_digest(check, nonce):
            return PlainTextResponse("ready\n", headers={"Cache-Control": "no-store"})
        return PlainTextResponse("ready\n", headers={
            "Cache-Control": "no-store", "X-Gemini-Bridge-Enforcement": "v1",
            "X-Gemini-Bridge-Catalog": origin,
        })

    app = mcp.streamable_http_app()
    # Add _StatelessGetRejectMiddleware BEFORE _SecretUrlAuthMiddleware so secret-url 404 auth still runs first.
    app.add_middleware(_StatelessGetRejectMiddleware)
    if auth_mode == "secret-url" and active_secret and secret_cid:
        app.add_middleware(_SecretUrlAuthMiddleware, secret=active_secret, connection_id=secret_cid)
    permissions.attach(app)
    original_lifespan = app.router.lifespan_context

    admin = WorkspaceAdmin(projects, permissions.store, origin, state / "projects.json", write_json,
                           file_cards=permissions.file_cards)

    async def cleanup():
        while True:
            for operation in (auth.purge_expired, *extensions.cleanup):
                try:
                    await asyncio.to_thread(operation)
                except (OSError, sqlite3.Error):
                    logging.getLogger(__name__).exception("Periodic cleanup failed")
            await asyncio.sleep(300)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with original_lifespan(app) as value, admin.listen():
            cleanup_task = asyncio.create_task(cleanup())
            try:
                yield value
            finally:
                cleanup_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cleanup_task
                for close in reversed(extensions.shutdown):
                    try:
                        await close()
                    except Exception:
                        logging.getLogger(__name__).exception("Plugin shutdown failed")
                await asyncio.to_thread(tasks.shutdown)

    app.router.lifespan_context = lifespan
    return app


def server(
    state, port, origin, *, power=False, plugins=None, nonce, auth_mode="oauth", secret_token=None,
    approval_wait=None,
):
    reap_dead_dirs(state / ".runs")
    app = build_app(
        state, port, origin, power=power, plugins=plugins, nonce=nonce,
        auth_mode=auth_mode, secret_token=secret_token, approval_wait=approval_wait,
    )
    return uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, access_log=False,
        proxy_headers=False, timeout_graceful_shutdown=3,
    ))
