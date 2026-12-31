"""MCP authorization and single-use execution. Owner decisions are local Native Messaging only."""

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import time
from pathlib import Path

from mcp import types
from .gembridge_ext.multi_engine.common import ENGINE_LABELS
from .gembridge_ext.model_result import (
    COMPACT_TOOLS,
    DIFF_OPT_OUT_TOOLS,
    compact_response,
    approval_payload,
)
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.fastmcp import FastMCP

from .agent_cli_adapters import approval_notice, prepare_dispatch, reply_session
from .control_store import Problem, Store
from .files import before_publish, path_bindings
from .i18n import t
from .permission_scope import Resolver, Scope, current_session, file_stamp, preview

active_call = contextvars.ContextVar("bridge_authorized_call")
logger = logging.getLogger(__name__)
executing_job = contextvars.ContextVar("bridge_executing_job", default=None)
secret_url_subject = contextvars.ContextVar("bridge_secret_url_subject", default=None)
_ACTIVE_APPROVAL_STATES = ("pending", "approved", "running")
_MAX_APPROVAL_WAIT_SECONDS = 45.0


def resolve_approval_wait_seconds(explicit: float | None = None) -> float:
    """Return bounded seconds to wait for local owner approval before returning pending."""
    if explicit is not None:
        return max(0.0, min(float(explicit), _MAX_APPROVAL_WAIT_SECONDS))
    raw = os.environ.get("GEMINI_BRIDGE_APPROVAL_WAIT_SECONDS", "0").strip()
    try:
        value = float(raw)
    except ValueError:
        return 0.0
    return max(0.0, min(value, _MAX_APPROVAL_WAIT_SECONDS))


def _strip_schema_titles(obj, *, _in_properties: bool = False):
    """Losslessly strip redundant Pydantic 'title' keys from JSON Schemas to cut prompt tokens."""
    if isinstance(obj, dict):
        return {
            k: _strip_schema_titles(v, _in_properties=not _in_properties and k == "properties")
            for k, v in obj.items()
            if _in_properties or k != "title"
        }
    if isinstance(obj, list):
        return [_strip_schema_titles(item) for item in obj]
    return obj


class ProtectedMCP(FastMCP):
    def _disabled_tools(self) -> dict[str, str]:
        permissions = getattr(self, "permissions", None)
        directory = permissions.store.directory if permissions is not None else None
        try:
            from .gembridge_ext.hub_bridge import get_disabled_tool_map
            return get_disabled_tool_map(directory)
        except Exception:
            return {}

    def _hidden_legacy_tools(self, available_tool_names: set[str]) -> set[str]:
        permissions = getattr(self, "permissions", None)
        directory = permissions.store.directory if permissions is not None else None
        try:
            from .gembridge_ext.hub_bridge import get_hidden_legacy_tools
            return get_hidden_legacy_tools(directory, available_tool_names=available_tool_names)
        except Exception:
            return set()

    async def list_tools(self):
        tools = await super().list_tools()
        disabled_map = self._disabled_tools()
        if disabled_map:
            tools = [tool for tool in tools if tool.name not in disabled_map]
        hidden_legacy = self._hidden_legacy_tools({tool.name for tool in tools})
        if hidden_legacy:
            tools = [tool for tool in tools if tool.name not in hidden_legacy]
        from .gembridge_ext.tool_descriptions import render_tool_descriptions

        permissions = getattr(self, "permissions", None)
        tools = render_tool_descriptions(tools, permissions.store.directory if permissions else None)
        receipt = {
            "required": ["id", "status", "next"],
            "properties": {
                "id": {"type": "string"},
                "status": {"const": "pending"},
                "next": {"type": "string"},
            },
        }
        messages = {"type": "array", "items": {"type": "object", "properties": {
            "from": {"type": "string"},
        }}}
        interrupted = {
            "required": ["interrupted_by_owner", "_owner_messages"],
            "properties": {"interrupted_by_owner": {"const": True}},
        }
        for tool in tools:
            slim_input = _strip_schema_titles(tool.inputSchema)
            if tool.name in COMPACT_TOOLS:
                slim_input.setdefault("properties", {})["compact_result"] = {
                    "type": "boolean",
                    "description": "默认 false；传 true 将列表/表格结果压缩为列式结构省上下文。",
                }
            if tool.name in DIFF_OPT_OUT_TOOLS:
                diff_desc = (
                    "默认 false（dry_run 或有告警时自动保留）；传 true 返回完整 unified diff。"
                    if tool.name == "patch_project_files"
                    else "默认 true；传 false 仅返回 diffSummary 省上下文。"
                )
                slim_input.setdefault("properties", {})["include_diff"] = {
                    "type": "boolean",
                    "description": diff_desc,
                }
            tool.inputSchema = {**slim_input, "properties": {
                **slim_input.get("properties", {}),
                "session_id": {"type": "string", "description": "有会话编号时原样传入。"},
            }}
            if tool.outputSchema:
                original = _strip_schema_titles(dict(tool.outputSchema))
                definitions = original.pop("$defs", None)
                orig_type = original.get("type")
                if orig_type == "object":
                    original.pop("type", None)
                is_wide_object = (
                    definitions is None
                    and (orig_type in (None, "object"))
                    and set(original.keys()) <= {"additionalProperties"}
                    and original.get("additionalProperties", True) is True
                )
                if is_wide_object:
                    tool.outputSchema = {
                        "type": "object",
                        "properties": {"_owner_messages": messages},
                    }
                    continue
                needs_branch_msgs = (
                    ("additionalProperties" in original and original["additionalProperties"] is not True)
                    or original.get("unevaluatedProperties") is False
                )
                if needs_branch_msgs:
                    original["properties"] = {**original.get("properties", {}), "_owner_messages": messages}
                variants = [original, interrupted]
                if tool.name not in ("approval_status", "cancel_approval"):
                    variants.append(receipt)
                tool.outputSchema = {
                    "type": "object",
                    "properties": {"_owner_messages": messages},
                    "anyOf": variants,
                }
                if definitions is not None:
                    tool.outputSchema["$defs"] = definitions
        return tools

    async def call_tool(self, name, arguments):
        disabled_map = self._disabled_tools()
        if name in disabled_map:
            raise PermissionError(
                f"内置插件「{disabled_map[name]}」已被用户在桌面控制台关闭，本次调用已拦截。"
            )
        token = get_access_token()
        subject = token.subject if token else secret_url_subject.get()
        if not subject:
            permissions = getattr(self, "permissions", None)
            directory = permissions.store.directory if permissions is not None else None
            raise PermissionError(t("permission.authentication_required", directory=directory))
        if name == "run_command" and (cancellation := getattr(self, "command_cancellation", None)):
            request_id = self._mcp_server.request_context.request_id
            return await cancellation.track(
                subject, request_id, lambda: self.permissions.call(subject, name, arguments)
            )
        return await self.permissions.call(subject, name, arguments)


class Permissions:
    def __init__(self, mcp, projects, auth, path, plugins, *, approval_wait: float | None = None):
        self.mcp, self.projects, self.auth = mcp, projects, auth
        self.approval_wait = approval_wait
        self.instance = auth.issuer
        self.store = Store(path, note_instance=self.instance)
        self.plugins = plugins
        self.resolver = Resolver(projects, self.store, plugins.tools)
        auth.ticket_binding = self.ticket_binding
        mcp.permissions = self
        self.local_jobs = {}
        self.background_jobs = {}
        self.links = None
        self.sync_links()
        self.store.register_catalog(self.instance, dict(projects.config, plugins=plugins.metadata, capabilities=plugins.capabilities), self.links)

        @mcp.tool(annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
        def approval_status(id: str) -> dict:
            """Query your one-time request by ID. A succeeded request includes its result."""
            raise RuntimeError(self._text("permission.authentication_required"))

        @mcp.tool(annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
        def cancel_approval(id: str) -> dict:
            """Cancel your pending request before the owner decides it."""
            raise RuntimeError(self._text("permission.authentication_required"))

    @staticmethod
    def current_call():
        return active_call.get()

    def _text(self, key):
        return t(key, directory=self.store.directory)

    def prepare_command(self, cid, command):
        directory = str(Path(self.store.path).resolve().parent)
        return prepare_dispatch(self.store, cid, command, ["gemini-bridge", "reply", "--state-dir", directory],
                                {"GEMINI_BRIDGE_STATE_DIR": directory})

    def sync_links(self):
        links = self.auth.connections()
        if links != self.links:
            self.store.sync_links(self.instance, links)
            self.links = links

    def identity(self, cid):
        self.sync_links()
        if cid not in self.links:
            raise PermissionError(self._text("permission.connection_expired"))

    def power_grant(self):
        cid, scope, revision = active_call.get()

        def still_allowed():
            if cid not in self.auth.connections():
                return False
            with self.store.read_tx() as db:
                current, policy = self.store.policy(db, cid, scope.project)
            return revision == current and scope.mode(policy) != "deny"

        return (cid, scope.project), still_allowed

    def target_allowed(self, path, scope):
        return str(path) in scope.targets or self.plugins.allows_download(Path(path), scope.permissions)

    def ticket_binding(self, path):
        cid, scope, revision = active_call.get()
        if not self.target_allowed(path, scope):
            raise PermissionError(self._text("permission.transfer_target_changed"))
        binding = {
            "cid": cid,
            "project": scope.project,
            "rights": scope.permissions,
            "revision": revision,
            "stamp": file_stamp(Path(path)),
        }
        session = current_session.get()
        if isinstance(session, dict) and session.get("token"):
            binding["session"] = {
                "token": session["token"],
                "revision": session["revision"],
                "mode": session["mode"],
            }
        return binding

    def verify_ticket(self, info):
        b = info.get("binding")
        if not b or b["cid"] not in self.auth.connections():
            raise PermissionError(self._text("permission.transfer_expired"))
        sess_binding = b.get("session")
        with self.store.read_tx() as db:
            revision, policy = self.store.policy(db, b["cid"], b["project"])
            cur_sess = (
                self.store.resolve_chat_session(db, b["cid"], sess_binding.get("token"))
                if isinstance(sess_binding, dict) and sess_binding.get("token")
                else None
            )
        path = Path(info["path"])
        generated = self.plugins.allows_download(path, b["rights"])
        if not generated and self.resolver.owner(path) != b["project"]:
            raise PermissionError(self._text("permission.transfer_project_changed"))
        scope = Scope(b["project"], tuple(b["rights"]), [], "")
        project_mode = scope.mode(policy)
        session_invalid = False
        if isinstance(sess_binding, dict) and sess_binding.get("token"):
            if (
                not cur_sess
                or cur_sess["revision"] != sess_binding.get("revision")
                or cur_sess["mode"] != sess_binding.get("mode")
                or self.effective_mode(project_mode, scope, cur_sess["mode"])[0] == "deny"
            ):
                session_invalid = True
        if (
            path.resolve() != path
            or file_stamp(path) != b["stamp"]
            or revision != b["revision"]
            or project_mode == "deny"
            or session_invalid
        ):
            raise PermissionError(self._text("permission.transfer_target_or_grant_changed"))

    @staticmethod
    def effective_mode(project_mode, scope, session_mode, *, lang=None):
        if project_mode == "deny":
            return "deny", None
        if not session_mode or session_mode == "inherit":
            return project_mode, None
        if session_mode == "disabled":
            return "deny", t("permission.session_disabled", lang=lang)
        is_read_only = scope.permissions == ("read",)
        if session_mode == "readonly":
            if is_read_only:
                return project_mode, None
            return "deny", t("permission.session_readonly", lang=lang)
        if session_mode == "ask":
            if not is_read_only and project_mode in ("allow", "ai_auto"):
                return "ask", None
            return project_mode, None
        return project_mode, None

    def _bound_project(self, session):
        project = session.get("project") if isinstance(session, dict) else None
        if isinstance(project, str) and project in self.projects.config["projects"]:
            return project
        return None

    def _project_root_path(self, project_id):
        spec = (self.projects.config.get("projects") or {}).get(project_id)
        root = spec.get("root") if isinstance(spec, dict) else None
        return Path(root) if isinstance(root, str) and root else None

    async def _await_approval_response(self, cid, aid, name, notes, *, session=None):
        wait_seconds = resolve_approval_wait_seconds(self.approval_wait)
        final_row = await self._wait_for_approval(cid, aid, wait_seconds, session=session)
        if final_row and final_row["status"] not in _ACTIVE_APPROVAL_STATES:
            lang = self.store.language()
            extra_notes = self.store.claim_pending_notes(
                self._session_cid(cid, session), name, session["token"] if session else None
            )
            combined_notes = [*(notes or []), *(extra_notes or [])]
            error_type = PermissionError
            if final_row["result"]:
                with self.store.read_tx() as db:
                    current_revision, _ = self.store.policy(db, final_row["cid"], final_row["project"])
                if current_revision == final_row["revision"]:
                    original = types.CallToolResult.model_validate_json(final_row["result"])
                    return self.attach_notes(original, combined_notes)
                err_msg = t("permission.project_permissions_changed", lang=lang)
            elif final_row["status"] == "denied":
                err_msg = t("permission.owner_denied", lang=lang)
            elif final_row["status"] == "failed":
                err_msg = t("permission.execution_failed", lang=lang)
                error_type = RuntimeError
            else:
                status = t(f"activity.status.{final_row['status']}", lang=lang)
                err_msg = t("permission.approval_closed", lang=lang, status=status)
            if combined_notes:
                err_result = types.CallToolResult(
                    isError=True, content=[types.TextContent(type="text", text=err_msg)]
                )
                return self.attach_notes(err_result, combined_notes)
            raise error_type(err_msg)
        receipt = {"id": aid, "status": "pending", "next": self._text("permission.approval_next")}
        if notes:
            receipt["_owner_messages"] = notes
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(receipt, ensure_ascii=False))],
            structuredContent=receipt,
        )

    async def call(self, cid, name, arguments):
        self.identity(cid)
        arguments = dict(arguments or {})
        compact = name in COMPACT_TOOLS and arguments.pop("compact_result", False) is True
        raw_include_diff = arguments.pop("include_diff", None) if name in DIFF_OPT_OUT_TOOLS else None
        omit_diff = name in DIFF_OPT_OUT_TOOLS and (
            raw_include_diff is False
            or (raw_include_diff is None and name == "patch_project_files" and not arguments.get("dry_run"))
        )
        session_id = arguments.pop("session_id", None)
        session = self.store.check_chat_ticket(cid, session_id)
        sess_ctx = current_session.set(session)
        try:
            with self.projects.snapshot(default_project=self._bound_project(session)):
                try:
                    result = await self._snapshot_call(
                        cid, name, arguments, session=session, compact_result=compact, omit_diff=omit_diff,
                    )
                    return (
                        compact_response(name, result, compact=compact, omit_diff=omit_diff)
                        if (compact or omit_diff)
                        else result
                    )
                except Exception as exc:
                    notes = self.store.claim_pending_notes(
                        self._session_cid(cid, session), name, session["token"] if session else None
                    )
                    if not notes:
                        raise
                    result = types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=str(exc))])
                    return self.attach_notes(result, notes)
        finally:
            current_session.reset(sess_ctx)

    @staticmethod
    def attach_notes(result, notes, raw=None):
        if not notes:
            return result
        extra = {"_owner_messages": notes}
        if isinstance(result, dict):
            return {**result, **extra}
        # FastMCP serializes an untyped dict as a text block and omits structuredContent.
        if isinstance(raw, dict):
            data = dict(raw if result.structuredContent is None else result.structuredContent)
            data.update(extra)
            result.structuredContent = data
            result.content = [types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False, separators=(",", ":")))]
        else:
            if result.structuredContent is not None:
                result.structuredContent.update(extra)
            result.content.append(types.TextContent(type="text", text=json.dumps(extra, ensure_ascii=False, separators=(",", ":"))))
        return result

    @staticmethod
    def _session_cid(cid, session):
        if isinstance(session, dict) and session.get("cid"):
            return session["cid"]
        return cid

    def owner_interruption(self, db, cid, tool, scope, session, *, deferred=False):
        if scope.permissions == ("read",):
            return None
        if "write" not in scope.permissions and tool.annotations and tool.annotations.readOnlyHint:
            return None
        now = time.time()
        note_cid = self._session_cid(cid, session)
        if not self.store.pending_steer(db, note_cid, now, session["token"] if session else None):
            return None
        data = {"interrupted_by_owner": True}
        # The approval worker has no MCP response. Leave notes queued for the next caller.
        if not deferred:
            data["_owner_messages"] = self.store.claim_notes(db, note_cid, tool.name, now, session["token"] if session else None)
        return types.CallToolResult(structuredContent=data, content=[
            types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))
        ])

    async def _snapshot_call(
        self, cid, name, arguments, *, session=None, compact_result=False, omit_diff=False,
    ):
        lang = self.store.language()
        tool = self.mcp._tool_manager.get_tool(name)
        if not tool:
            raise ValueError(t("permission.unknown_tool", lang=lang))
        metadata = tool.fn_metadata
        a = metadata.arg_model.model_validate(metadata.pre_parse_json(arguments)).model_dump(
            mode="json", by_alias=True
        )
        if name == "approval_status":
            wait_seconds = resolve_approval_wait_seconds(self.approval_wait)
            await self._wait_for_approval(cid, a["id"], wait_seconds, session=session)
            result = self.status(cid, a["id"], session=session)
            return self.attach_notes(result, self.store.claim_pending_notes(self._session_cid(cid, session), name, session["token"] if session else None))
        if name == "cancel_approval":
            row = self.store.decide(a["id"], "cancel", cid, session=session)
            result = {"id": row["id"], "status": row["status"]}
            return self.attach_notes(result, self.store.claim_pending_notes(self._session_cid(cid, session), name, session["token"] if session else None))
        bound_project = self._bound_project(session)
        if bound_project and "project" in a and a["project"] is None:
            a["project"] = bound_project
        try:
            scope = self.resolver.resolve(cid, name, a)
        except (OSError, ValueError) as exc:
            with self.store.tx() as db:
                self.store.event(
                    db,
                    None,
                    cid,
                    a.get("project"),
                    name,
                    "denied",
                    t("permission.invalid_operation_scope", lang=lang),
                    str(exc)[:800],
                )
            raise
        with self.store.tx() as db:
            revision, policy = self.store.policy(db, cid, scope.project)
            cur_sess = self.store.resolve_chat_session(db, cid, session["token"]) if session else None
            if session and cur_sess is None:
                raise PermissionError(t("permission.session_expired", lang=lang))
            if session and cur_sess.get("project") != session.get("project"):
                raise PermissionError(t("permission.session_changed_retry", lang=lang))
            session = cur_sess
            project_mode = scope.mode(policy)
            mode, session_deny_reason = self.effective_mode(
                project_mode, scope, session["mode"] if session else None, lang=lang
            )
            if mode == "deny":
                summary = session_deny_reason or self._activity_summary(name, a, scope, lang=lang)
                self.store.event(db, None, cid, scope.project, name, "denied", summary)
        if mode == "deny":
            raise PermissionError(session_deny_reason or t("permission.project_action_denied", lang=lang))
        from .gembridge_ext.plan_gate import check_plan_gate

        plan_gate_res = check_plan_gate(
            self.store.directory, action=name, args=a, scope=scope, project_root=self._project_root_path(scope.project),
        )
        if plan_gate_res["decision"] == "deny":
            with self.store.tx() as db:
                self.store.event(db, None, cid, scope.project, name, "denied", plan_gate_res["reason"][:800])
            raise PermissionError(plan_gate_res["reason"])
        if plan_gate_res["decision"] == "ask":
            mode = "ask"
        if mode in ("ask", "ai_assist", "ai_auto"):
            if len(json.dumps(a)) > 4 * 1024 * 1024:
                raise ValueError(t("permission.approval_too_large", lang=lang))
            allow_hints = policy.get("read") == "allow"
            signature, diff = await asyncio.to_thread(
                preview, name, a, scope, lang=lang, allow_hints=allow_hints
            )
            ai_review = None
            auto_approved_by_ai = False
            if mode in ("ai_assist", "ai_auto"):
                from .gembridge_ext.ai_reviewer import review_action

                ai_review = await asyncio.to_thread(
                    review_action,
                    self.store.directory,
                    action=name,
                    project=scope.project,
                    targets=scope.targets,
                    impact=scope.localized_impact(lang=lang),
                    diff=diff or "",
                    args=a,
                    lang=lang,
                )
                if (
                    mode == "ai_auto"
                    and ai_review.get("ok")
                    and ai_review.get("consistent")
                    and ai_review.get("risk") == "low"
                ):
                    auto_approved_by_ai = True
            if auto_approved_by_ai:
                with self.store.tx() as db:
                    if self.store.policy(db, cid, scope.project)[0] != revision:
                        raise PermissionError(t("permission.policy_changed_retry", lang=lang))
                    if session:
                        fresh_sess = self.store.resolve_chat_session(db, cid, session["token"])
                        if not fresh_sess or fresh_sess["revision"] != session["revision"]:
                            raise PermissionError(t("permission.session_changed_retry", lang=lang))
                    if interrupted := self.owner_interruption(db, cid, tool, scope, session):
                        return interrupted
                    ai_sum = (ai_review or {}).get("summary") or ""
                    prefix = "[AI 自动放行]" if str(lang).lower().startswith("zh") else "[AI Auto-Approved]"
                    self.store.event(
                        db,
                        None,
                        cid,
                        scope.project,
                        name,
                        "approved",
                        f"{prefix} {ai_sum}".strip()[:400],
                    )
            else:
                with self.store.tx() as db:
                    if self.store.policy(db, cid, scope.project)[0] != revision:
                        raise PermissionError(t("permission.policy_changed_retry", lang=lang))
                    if session:
                        fresh_sess = self.store.resolve_chat_session(db, cid, session["token"])
                        if not fresh_sess or fresh_sess["revision"] != session["revision"]:
                            raise PermissionError(t("permission.session_changed_retry", lang=lang))
                    if interrupted := self.owner_interruption(db, cid, tool, scope, session):
                        return interrupted
                    snap_payload = {"signature": signature, "permissions": scope.permissions, "mode": mode}
                    if plan_gate_res.get("plan_id"):
                        snap_payload["planGate"] = {
                            "planId": plan_gate_res["plan_id"],
                            "approvedRevision": plan_gate_res["approved_revision"],
                            "outOfScope": plan_gate_res.get("out_of_scope") or [],
                        }
                    if ai_review is not None:
                        snap_payload["aiReview"] = ai_review
                    if session:
                        snap_payload["session"] = {"token": session["token"], "revision": session["revision"]}
                        if name == "run_command":
                            snap_payload["replyNotice"] = approval_notice(a["command"], lang=lang)
                    display_impact = scope.localized_impact(lang=lang)
                    if plan_gate_res["decision"] == "ask" and plan_gate_res.get("reason"):
                        display_impact = f"{plan_gate_res['reason']} · {display_impact}"[:1800]
                    aid = self.store.enqueue(
                        db,
                        self.instance,
                        cid,
                        scope.project,
                        name,
                        scope.targets,
                        scope.impact,
                        diff,
                        a,
                        snap_payload,
                        revision,
                        project_asks=project_mode in ("ask", "ai_assist", "ai_auto"),
                        compact_result=compact_result,
                        omit_diff=omit_diff,
                        display_impact=display_impact,
                        lang=lang,
                    )
                    notes = self.store.claim_notes(
                        db, self._session_cid(cid, session), name, time.time(), session["token"] if session else None
                    )
                return await self._await_approval_response(cid, aid, name, notes, session=session)
        return await self.execute(cid, name, a, scope, revision, session=session)

    @staticmethod
    def describe(result):
        data = result.structuredContent or {}
        if data.get("interrupted_by_owner"):
            return "interrupted", None
        # Log task output on explicit status reads. Never persist bearer download URLs in the activity feed.
        state = data.get("state") or data.get("status")
        if result.isError:
            status = "failed"
        elif state in ("running", "pending", "queued", "failed", "cancelled", "timed_out", "interrupted"):
            status = "running" if state == "queued" else state
        elif data.get("ok") is False:
            status = "failed"
        else:
            status = (
                "failed"
                if data.get("exit_code") not in (None, 0) or data.get("timed_out")
                else "succeeded"
            )
        log = data.get("log_tail") or data.get("stderr") or data.get("stdout") or data.get("error") or data.get("digest")
        if not log:
            log = data.get("result") if isinstance(data.get("result"), str) else None
        return status, log[-1600:] if isinstance(log, str) else None

    def bind_job(self, stop, state):
        call_id, approval_id, cid = executing_job.get()
        self.store.bind_local_job(self.instance, call_id, approval_id, cid)
        self.local_jobs[call_id] = (stop, state)

    async def monitor_jobs(self):
        while True:
            if self.local_jobs:
                try:
                    requested = self.store.requested_stops(self.instance)
                    for call_id, (stop, state) in list(self.local_jobs.items()):
                        if call_id in requested and state() == "running":
                            await stop()
                        status = state()
                        if status != "running" and call_id in self.background_jobs:
                            self.store.finish_tool_call(self.instance, call_id, status, background=True)
                            context = self.background_jobs.pop(call_id)
                            self.local_jobs.pop(call_id)
                            self._notify_tool_finished(context)
                except Exception:
                    logger.exception("Could not update local job state")
            await asyncio.sleep(.12)

    @staticmethod
    def _activity_summary(name, args, scope, *, lang=None):
        if name == "run_command":
            raw_cmd = str((args or {}).get("command") or "").strip()
            if raw_cmd:
                compact_cmd = " ".join(raw_cmd.split())
                if len(compact_cmd) > 600:
                    compact_cmd = compact_cmd[:597] + "…"
                cwd = str(scope.targets[0]).strip() if scope and getattr(scope, "targets", None) else ""
                if cwd:
                    return f"{compact_cmd} · {cwd}"[:2000]
                return compact_cmd[:2000]
        return scope.summary(lang=lang)

    @staticmethod
    def _call_summary(name, args, scope):
        if name in ("agent_consult", "agent_delegate"):
            eng = str((args or {}).get("engine") or "").strip().lower()
            prompt_text = " ".join(str((args or {}).get("prompt") or "").split())
            label = ENGINE_LABELS.get(eng, "")
            prefix = f"[{label}]" if label else ""
            if prefix and prompt_text:
                return f"{prefix} {prompt_text}"[:240]
            if prompt_text:
                return prompt_text[:240]
            return prefix or None
        if name in ("agent_job_status", "agent_job_cancel"):
            return str((args or {}).get("job_id") or "").strip()[:96] or None
        if name == "run_command":
            cmd = str((args or {}).get("command") or "").strip().splitlines()
            if cmd:
                first = " ".join(cmd[0].split())
                if first:
                    return first[:96]
        if name in ("git_read", "git_exec"):
            sub = str((args or {}).get("action") or (args or {}).get("subcommand") or "").strip()
            extra = [str(x) for x in ((args or {}).get("args") or [])[:2] if isinstance(x, str) and x.strip()]
            text = " ".join([sub, *extra]).strip()
            if text:
                return text[:96]
        if name in ("search_files", "list_windows"):
            q = str((args or {}).get("query") or "").strip()
            if q:
                return q[:96]
        if name == "run_task":
            task = str((args or {}).get("task") or "").strip()
            if task:
                return task[:96]
        if scope and getattr(scope, "targets", None):
            target = str(scope.targets[0] or "").strip()
            if target:
                parts = [p for p in target.replace("\\", "/").split("/") if p]
                short = "/".join(parts[-2:]) if len(parts) > 2 else target
                return short[:96]
        return None

    async def execute(self, cid, name, args, scope, revision, signature=(), approval_id=None, session=None):
        token = path_bindings.set({})
        call_id = None
        job_token = None
        result = None
        state, status, log = "failed", "failed", None
        failure = None
        verification_snapshot = None
        try:
            tool, session, call_id, result = self._prepare_execution(cid, name, args, scope, revision, approval_id, session)
            if call_id is not None:
                try:
                    from .gembridge_ext.plan_gate import capture_verification_snapshot

                    verification_snapshot = capture_verification_snapshot(
                        self.store.directory, action=name, args=args, scope=scope,
                    )
                except Exception:
                    logger.debug("Plan gate pre-execution snapshot failed", exc_info=True)
                job_token = executing_job.set((call_id, approval_id, cid))
                result = await self._invoke_tool(tool, cid, name, args, scope, revision, signature, session=session)
            state, log = self.describe(result)
            status = self.local_jobs[call_id][1]() if call_id in self.local_jobs else state
            return result
        except asyncio.CancelledError:
            state = status = "interrupted"
            raise
        except Exception as exc:
            state = status = "failed"
            failure = str(exc)[:800]
            raise
        finally:
            if job_token is not None:
                executing_job.reset(job_token)
            path_bindings.reset(token)
            if call_id is not None or result is not None or (approval_id is None and failure is not None):
                background = status == "running" and call_id in self.local_jobs
                self._record_execution(cid, name, args, scope, approval_id, call_id, state, status,
                                       log, result, failure, background=background,
                                       verification_snapshot=verification_snapshot)
                if not background:
                    self.local_jobs.pop(call_id, None)

    def _prepare_execution(self, cid, name, args, scope, revision, approval_id, session):
        tool = self.mcp._tool_manager.get_tool(name)
        current = self.resolver.resolve(cid, name, args)
        if current != scope:
            raise PermissionError(self._text("permission.operation_target_changed"))
        with self.store.tx() as db:
            rev, policy = self.store.policy(db, cid, scope.project)
            if rev != revision or scope.mode(policy) == "deny":
                raise PermissionError(self._text("permission.project_permissions_changed"))
            if session is not None:
                cur_sess = self.store.resolve_chat_session(db, cid, session["token"])
                if (
                    not cur_sess
                    or cur_sess["revision"] != session["revision"]
                    or self.effective_mode(scope.mode(policy), scope, cur_sess["mode"])[0] == "deny"
                ):
                    raise PermissionError(self._text("permission.session_changed_abort"))
                session = cur_sess
            if interrupted := self.owner_interruption(db, cid, tool, scope, session, deferred=approval_id is not None):
                return tool, session, None, interrupted
            call_summary = self._call_summary(name, args, scope)
            call_id = self.store.start_tool_call(
                db, self.instance, scope.project, name, summary=call_summary,
                chat_path=session["path"] if session else None,
                connection_id=cid, job_id=args.get("job_id") if name in ("agent_job_status", "agent_job_cancel") else None,
            )
        return tool, session, call_id, None

    def _record_execution(self, cid, name, args, scope, approval_id, call_id, state, status,
                          log, result, failure, *, background, verification_snapshot=None):
        lang = self.store.language()
        summary = failure if failure is not None else self._activity_summary(name, args, scope, lang=lang)
        with self.store.tx() as db:
            call = self.store.tool_call(db, self.instance, call_id) if call_id else None
            if call is not None and name in ("agent_consult", "agent_delegate"):
                data = getattr(result, "structuredContent", None) or {}
                if isinstance(data, dict):
                    if data.get("jobId"):
                        call = {**dict(call), "job_id": data["jobId"]}
                    elif isinstance(data.get("jobs"), list):
                        fanout_ids: list[str] = []
                        for item in data["jobs"]:
                            jid = str((item or {}).get("jobId") or "").strip() if isinstance(item, dict) else ""
                            if jid and jid not in fanout_ids:
                                fanout_ids.append(jid)
                        if fanout_ids:
                            call = {**dict(call), "job_id": ",".join(fanout_ids)}
            # Background receipts acknowledge launch. The terminal event carries the call ID.
            context = {"call": call, "call_id": call_id if not background else None}
            if approval_id is None:
                self.store.event(db, None, cid, scope.project, name, state, summary, log, **context)
            else:
                approval = db.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
                approval_status = state if state in ("failed", "interrupted") else "succeeded"
                if failure is None:
                    summary = f"{summary} · {t(f'activity.status.{state}', lang=lang)}"
                # Use MCP wire names (_meta) so annotations survive the approval round trip.
                receipt = result.model_dump_json(by_alias=True) if result is not None and failure is None else None
                self.store.finish(db, approval, approval_status, summary, receipt, log, **context)
            if call is not None and not background:
                self.store.close_tool_call(db, call, status)
        # Keep the original identity across tab changes and deletion of the active call row.
        identity = self._call_sync_identity(call)
        if background:
            self.background_jobs[call_id] = identity
        elif call is not None:
            self._notify_tool_finished(identity)
        if failure is None and state in ("succeeded", "completed"):
            try:
                from .gembridge_ext.plan_gate import on_tool_succeeded

                on_tool_succeeded(
                    self.store.directory,
                    action=name,
                    args=args,
                    scope=scope,
                    result=result,
                    verification_snapshot=verification_snapshot,
                )
            except Exception:
                logger.debug("Plan gate post-execution hook failed", exc_info=True)

    def _call_sync_identity(self, call):
        if call is None:
            return ("", "")
        try:
            chat_id, _title, turn_id, _prompt = self.store._call_context(call)
            return (str(chat_id or ""), str(turn_id or ""))
        except Exception:
            logger.debug("Could not resolve tool call sync identity", exc_info=True)
            return ("", "")

    def _notify_tool_finished(self, identity):
        try:
            from .gembridge_ext.host_chat_sync import notify_tool_finished

            chat_id, turn_id = identity
            notify_tool_finished(self.store.path.parent, chat_id=chat_id, turn_id=turn_id)
        except Exception:
            logger.debug("Could not notify host chat sync", exc_info=True)

    async def _invoke_tool(self, tool, cid, name, args, scope, revision, signature, session=None):
        stamps = {path: stamp for path, stamp, *_ in signature} if scope.window_identity is None else {}

        def validate_publish(path):
            if (
                not self.target_allowed(path, scope)
                or path.resolve() != path
                or (str(path) in stamps and file_stamp(path) != stamps[str(path)])
            ):
                raise PermissionError(self._text("permission.file_changed"))
            if cid not in self.auth.connections():
                raise PermissionError(self._text("permission.connection_revoked"))
            with self.store.read_tx() as db:
                if self.store.policy(db, cid, scope.project)[0] != revision:
                    raise PermissionError(self._text("permission.grant_changed"))
                if session is not None:
                    cur_sess = self.store.resolve_chat_session(db, cid, session["token"])
                    if not cur_sess or cur_sess["revision"] != session["revision"]:
                        raise PermissionError(self._text("permission.session_changed_abort"))

        try:
            from .gembridge_ext.multi_engine.pilot_policy import resolve_turn_reminder_key
            turn_key = resolve_turn_reminder_key(session=session)
        except Exception:
            turn_key = ""

        context = active_call.set((cid, scope, revision))
        sess_ctx = current_session.set(session)
        plugin_tool = self.plugins.tools.get(name)
        publishes = name in {"apply_patch", "write_file", "patch_project_files", "write_project_files"} or (
            plugin_tool and plugin_tool.protects_publish
        )
        publish_token = before_publish.set(validate_publish if publishes else None)
        binding = reply_session.set(session["token"] if name == "run_command" and session else None)
        try:
            raw = await tool.run(args)
        finally:
            reply_session.reset(binding)
            before_publish.reset(publish_token)
            current_session.reset(sess_ctx)
            active_call.reset(context)
        if name == "file_access_scope":
            with self.store.read_tx() as db:
                raw["registered_projects"] = [
                    p
                    for p in self.projects.config["projects"]
                    if self.store.policy(db, cid, p)[1].get("read", "deny") != "deny"
                ]
        if name == "run_task":
            self.remember_handle(raw["job_id"], "task", cid, scope, session=session)
        if plugin_tool and plugin_tool.on_result:
            sess_ctx2 = current_session.set(session)
            try:
                plugin_tool.on_result(self, cid, name, scope, raw)
            finally:
                current_session.reset(sess_ctx2)
        try:
            from .gembridge_ext.multi_engine.delegate_guard import attach_tool_pilot_guards
            raw = attach_tool_pilot_guards(
                self.store.directory, tool_name=name, args=args, scope=scope, raw=raw, session=session, tool=tool,
                turn_key=turn_key,
            )
        except Exception:
            pass
        _REDACT_EXEMPT_TOOLS = frozenset({
            "read_file", "project_inspect", "list_directory", "git_read",
            "read_image", "parse_doc", "apply_patch", "patch_project_files",
            "write_file", "write_project_files", "delete_file",
        })
        should_redact = name not in _REDACT_EXEMPT_TOOLS
        if should_redact and isinstance(raw, (dict, list, tuple, str)):
            try:
                from .gembridge_ext.redactor import redact_json

                raw = redact_json(raw, state_dir=self.store.directory)
            except Exception:
                pass
        if file_cards := getattr(self, "file_cards", None):
            file_cards.publish(name, raw, session)
        converted = tool.fn_metadata.convert_result(raw)
        if isinstance(converted, types.CallToolResult):
            result = converted
        else:
            blocks, data = converted if isinstance(converted, tuple) else (converted, None)
            result = types.CallToolResult(content=blocks, structuredContent=data)
        if should_redact:
            try:
                from .gembridge_ext.redactor import redact_json, redact_text

                if result.content:
                    for block in result.content:
                        if getattr(block, "type", None) == "text" and isinstance(getattr(block, "text", None), str):
                            block.text = redact_text(block.text, state_dir=self.store.directory)
                if result.structuredContent is not None:
                    result.structuredContent = redact_json(result.structuredContent, state_dir=self.store.directory)
            except Exception:
                pass
        if executing_job.get()[1] is None:
            return self.attach_notes(
                result,
                self.store.claim_pending_notes(self._session_cid(cid, session), name, session["token"] if session else None),
                raw,
            )
        return result

    def remember_handle(self, key, kind, cid, scope, *, session=None):
        sess = session if session is not None else current_session.get()
        sess_token = sess["token"] if isinstance(sess, dict) else None
        with self.store.tx() as db:
            db.execute(
                "INSERT INTO handles(id,kind,cid,project,permission,target,session_token) VALUES (?,?,?,?,?,?,?)",
                (key, kind, cid, scope.project, scope.permissions[0], scope.targets[0], sess_token),
            )

    async def _wait_for_approval(self, cid, aid, wait_seconds, *, session=None):
        """Poll SQLite briefly so quick local approvals finish within the same MCP round-trip."""
        if wait_seconds <= 0:
            return None
        deadline = time.monotonic() + wait_seconds
        while True:
            if cid not in self.auth.connections():
                raise PermissionError(self._text("permission.connection_expired"))
            self.store.expire_if_needed()
            with self.store.read_tx() as db:
                row = db.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
                if not row or not self.store.approval_accessible(db, row, cid, session=session):
                    return None
                if row["status"] not in _ACTIVE_APPROVAL_STATES:
                    return row
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return row
            await asyncio.sleep(min(0.2, remaining))

    def status(self, cid, aid, *, session=None):
        self.store.expire_if_needed()
        with self.store.read_tx() as db:
            row = db.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
            if not row or not self.store.approval_accessible(db, row, cid, session=session):
                raise Problem("not_found", self._text("approval.unknown_request"))
            reply = {"id": aid, "status": "running" if row["status"] == "approved" else row["status"]}
            if not row["result"] or self.store.policy(db, row["cid"], row["project"])[0] != row["revision"]:
                return reply
        # Render the authorized snapshot after closing the transaction. The
        # persisted result stays intact for audit and synchronous approvals.
        original = types.CallToolResult.model_validate_json(row["result"])
        omit_diff = bool(row["omit_diff"]) if "omit_diff" in row.keys() else False
        reply["result"], extra = approval_payload(
            row["action"], original, row["compact_result"], omit_diff=omit_diff,
        )
        if original.structuredContent and original.structuredContent.get("interrupted_by_owner"):
            reply["interrupted_by_owner"] = True
        receipt = types.TextContent(type="text", text=json.dumps(reply, ensure_ascii=False, separators=(",", ":")))
        return types.CallToolResult(content=[receipt, *extra], structuredContent=reply)

    async def run_approved(self, row):
        session_project = None
        cur_sess = None
        try:
            snapshot = json.loads(row["snapshot"]) if row["snapshot"] else None
        except ValueError:
            snapshot = None
        if isinstance(snapshot, dict) and isinstance(snapshot.get("session"), dict):
            sess_token = snapshot["session"].get("token")
            if sess_token:
                with self.store.read_tx() as db:
                    cur_sess = self.store.resolve_chat_session(db, row["cid"], sess_token)
                session_project = self._bound_project(cur_sess)
        sess_ctx = current_session.set(cur_sess)
        try:
            with self.projects.snapshot(default_project=session_project):
                return await self._snapshot_run_approved(row)
        finally:
            current_session.reset(sess_ctx)

    async def _snapshot_run_approved(self, row):
        aid, cid, name = row["id"], row["cid"], row["action"]
        try:
            self.identity(cid)
            args = json.loads(row["args"])
            scope = self.resolver.resolve(cid, name, args)
            lang = self.store.language()
            signature, _ = await asyncio.to_thread(preview, name, args, scope, lang=lang)
            with self.store.tx() as db:
                self.store.expire(db)
                latest = db.execute("SELECT * FROM approvals WHERE id=?", (aid,)).fetchone()
                if latest["status"] != "approved":
                    return
                rev, policy = self.store.policy(db, cid, scope.project)
                snapshot = json.loads(latest["snapshot"])
                if not isinstance(snapshot, dict) or "permissions" not in snapshot or "signature" not in snapshot:
                    self.store.finish(db, row, "stale", t("permission.approval_stale", lang=lang))
                    return
                expected_mode = "ask"
                decision = snapshot.get("decision")
                saved_mode = snapshot.get("mode")
                if saved_mode in ("ask", "ai_assist", "ai_auto"):
                    expected_mode = saved_mode
                if decision in ("allow_all", "allow_similar"):
                    expected_mode = "allow"
                expected_permissions = tuple(snapshot["permissions"])
                expected_signature = snapshot["signature"]
                sess_snap = snapshot.get("session")
                cur_sess = None
                session_ok = True
                if isinstance(sess_snap, dict):
                    cur_sess = self.store.resolve_chat_session(db, cid, sess_snap.get("token"))
                    session_ok = bool(cur_sess and cur_sess["revision"] == sess_snap.get("revision"))
                proj_mode = scope.mode(policy)
                eff_mode, _ = self.effective_mode(proj_mode, scope, cur_sess["mode"] if cur_sess else None)
                pg_snap = snapshot.get("planGate")
                plan_gate_downgraded = isinstance(pg_snap, dict) and bool(pg_snap.get("outOfScope"))
                if decision in ("allow_all", "allow_similar"):
                    mode_ok = proj_mode == "allow" and eff_mode != "deny"
                elif plan_gate_downgraded:
                    mode_ok = eff_mode != "deny"
                else:
                    mode_ok = eff_mode == expected_mode
                from .gembridge_ext.plan_gate import revalidate_approved_plan

                plan_ok = revalidate_approved_plan(self.store.directory, scope.project, snapshot)
                if (
                    scope.project != row["project"]
                    or scope.permissions != expected_permissions
                    or not session_ok
                    or not mode_ok
                    or not plan_ok
                    or rev != latest["revision"]
                    or scope.targets != json.loads(row["targets"])
                    or signature != expected_signature
                    or scope.impact != row["impact"]
                ):
                    self.store.finish(db, row, "stale", t("permission.approval_stale", lang=lang))
                    return
                db.execute("UPDATE approvals SET status='running' WHERE id=?", (aid,))
            self.identity(cid)
            await self.execute(cid, name, args, scope, rev, signature, aid, session=cur_sess)
        except Exception as exc:
            with self.store.tx() as db:
                state = db.execute("SELECT status FROM approvals WHERE id=?", (aid,)).fetchone()[0]
                if state in ("running", "approved"):
                    self.store.finish(
                        db, row, "failed" if state == "running" else "stale", str(exc)[:800]
                    )

    async def worker(self):
        with self.store.tx() as db:
            for r in db.execute(
                "SELECT * FROM approvals WHERE instance=? AND status='running'", (self.instance,)
            ).fetchall():
                self.store.finish(db, r, "failed", self._text("permission.service_interrupted"))
        next_cleanup = next_sync = 0
        while True:
            try:
                if time.time() >= next_sync:
                    self.sync_links()
                    next_sync = time.time() + 5
                with self.store.tx() as db:
                    self.store.expire(db)
                    if time.time() >= next_cleanup:
                        cutoff = time.time() - 86400 * 7
                        db.execute(
                            "DELETE FROM approvals WHERE created<? AND status NOT IN ('approved','pending','running')",
                            (cutoff,),
                        )
                        db.execute("DELETE FROM activity WHERE created<?", (cutoff,))
                        next_cleanup = time.time() + 3600
                    row = db.execute(
                        "SELECT * FROM approvals WHERE instance=? AND status='approved' ORDER BY created LIMIT 1",
                        (self.instance,),
                    ).fetchone()
                if row:
                    await self.run_approved(row)
                    continue
            except Exception:
                logger.exception("Local approval worker failed")
            await asyncio.sleep(0.3)

    def attach(self, app):
        if cancellation := getattr(self.mcp, "command_cancellation", None):
            cancellation.install(app, self.mcp.settings.streamable_http_path)
        original = app.router.lifespan_context

        @contextlib.asynccontextmanager
        async def lifespan(app):
            async with original(app) as state:
                monitor = asyncio.create_task(self.monitor_jobs())
                worker = asyncio.create_task(self.worker())
                try:
                    yield state
                finally:
                    monitor.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await monitor
                    worker.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await worker

        app.router.lifespan_context = lifespan
