"""Antigravity CLI(agy): 프로세스와 대화를 presence lock 으로 짝짓고 상태 DB 를 읽는다.

문서화되지 않은 내부 형식이므로 agy 업데이트에 깨질 수 있다.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path

from . import procs
from .model import Message, Session, Status, clean, mtime, one_line, tail_json

_LOCK = re.compile(r"/antigravity-cli/presence/([0-9a-f-]{36})\.lock$")
_SESSION_ID = re.compile(r"[0-9a-f-]{36}")
_SUBCOMMANDS = {
    "acp", "agent", "agents", "agentview", "changelog", "conversations", "help", "install",
    "login", "logout", "mcp", "mic-serve", "models", "plugin", "plugins", "remote-control",
    "server", "update", "usage",
}
_RUNNING = {"CASCADE_RUN_STATUS_RUNNING", "CASCADE_RUN_STATUS_BUSY", "CASCADE_RUN_STATUS_CANCELING"}


def data_dir(home: Path) -> Path:
    return home / ".gemini" / "antigravity-cli"


def transcript_path(session_id: str, home: Path) -> Path:
    return data_dir(home) / "brain" / session_id / ".system_generated/logs/transcript.jsonl"


def _timestamp(text: str | None) -> float | None:
    try:
        value = datetime.fromisoformat(str(text)).timestamp()
    except (ValueError, OverflowError):
        return None
    return value if value > 0 else None


def _summaries(home: Path, ids: list[str]) -> dict[str, sqlite3.Row]:
    path = data_dir(home) / "conversation_summaries.db"
    if not ids or not path.exists():
        return {}
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)
    try:
        db.row_factory = sqlite3.Row
        marks = ",".join("?" * len(ids))
        rows = db.execute(
            "select conversation_id, title, preview, status, not_fully_idle, has_waiting_steps,"
            " non_top_level, last_modified_time from conversation_summaries"
            f" where conversation_id in ({marks})",
            ids,
        ).fetchall()
    finally:
        db.close()
    return {r["conversation_id"]: r for r in rows}


def _status(row: sqlite3.Row) -> tuple[Status, str]:
    if row["has_waiting_steps"]:
        return Status.NEEDS_INPUT, ""
    if row["not_fully_idle"] or row["status"] in _RUNNING:
        return Status.WORKING, ""
    if row["status"] == "CASCADE_RUN_STATUS_IDLE":
        return Status.IDLE, ""
    return Status.UNKNOWN, one_line(row["status"])


def collect(home: Path | None = None, proc: Path = procs.PROC) -> list[Session]:
    home = home or Path.home()
    found: list[tuple[int, list[str]]] = []
    for pid in procs.pids(proc):
        if procs.comm(pid, proc) != "agy":
            continue
        ids = sorted({m.group(1) for f in procs.open_files(pid, proc) if (m := _LOCK.search(f))})
        args = procs.cmdline(pid, proc)
        if not ids and len(args) > 1 and args[1] in _SUBCOMMANDS:
            continue  # 세션이 아닌 관리용 명령
        found.append((pid, ids))

    rows = _summaries(home, [i for _, ids in found for i in ids])
    sessions = []
    for pid, ids in found:
        where = clean(procs.cwd(pid, proc))
        if not ids:
            sessions.append(Session("agy", None, pid, where, "(열린 대화 없음)", Status.UNKNOWN))
            continue
        for conversation in ids:
            row = rows.get(conversation)
            if row is None:
                sessions.append(Session("agy", conversation, pid, where, "(새 대화)", Status.UNKNOWN))
                continue
            if row["non_top_level"]:
                continue  # subagent 대화
            status, detail = _status(row)
            times = [_timestamp(row["last_modified_time"]), mtime(transcript_path(conversation, home))]
            sessions.append(
                Session(
                    tool="agy",
                    session_id=conversation,
                    pid=pid,
                    cwd=where,
                    title=one_line(row["title"] or row["preview"]),
                    status=status,
                    detail=detail,
                    last_activity=max((t for t in times if t), default=None),
                )
            )
    return sessions


def _brief(args: object) -> str:
    if isinstance(args, dict):
        for name in ("toolSummary", "CommandLine", "Path"):
            if args.get(name):
                # 값이 JSON 문자열(따옴표 포함)로 저장돼 있다.
                return one_line(args[name]).strip('"')[:120]
    return ""


def _messages(record: dict) -> list[Message]:
    kind = record.get("type")
    if kind == "USER_INPUT":
        text = str(record.get("content") or "")
        match = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, re.S)
        text = clean(match.group(1) if match else text).strip()
        return [Message("user", text)] if text else []
    out = []
    if kind == "PLANNER_RESPONSE":
        if reply := clean(record.get("content")).strip():
            out.append(Message("assistant", reply))
        for call in record.get("tool_calls") or []:
            if isinstance(call, dict):
                out.append(Message("tool", one_line(f"{call.get('name')}  {_brief(call.get('args'))}")))
    return out


def history(session_id: str | None, limit: int = 40, home: Path | None = None) -> list[Message]:
    if not session_id or not _SESSION_ID.fullmatch(session_id):
        return []
    path = transcript_path(session_id, home or Path.home())
    if not path.exists():
        return []
    found: list[Message] = []
    for record in tail_json(path, 1024 * 1024):
        found[:0] = _messages(record)
        if len(found) >= limit:
            break
    return found[-limit:]
