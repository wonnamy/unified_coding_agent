"""Claude Code: `claude agents --json` 과 대화 기록(JSONL)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .model import Message, Session, Status, clean, mtime, one_line, tail_json

_SESSION_ID = re.compile(r"[0-9A-Za-z-]+")


def binary() -> str | None:
    fallback = Path.home() / ".local/bin/claude"
    return shutil.which("claude") or (str(fallback) if fallback.exists() else None)


def config_dir(home: Path) -> Path:
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env) if env else home / ".claude"


def transcript_path(session_id: str | None, home: Path) -> Path | None:
    if not session_id or not _SESSION_ID.fullmatch(session_id):
        return None
    return next((config_dir(home) / "projects").glob(f"*/{session_id}.jsonl"), None)


def _status(entry: dict) -> tuple[Status, str]:
    status, state = entry.get("status"), entry.get("state")
    # 프로세스가 살아 있으면 status 를 믿는다. 답변을 마치고 쉬는 백그라운드 세션도
    # state 는 "blocked" 로 나올 수 있다.
    if status == "waiting" or (status is None and state == "blocked"):
        return Status.NEEDS_INPUT, one_line(entry.get("waitingFor"))
    if status in ("busy", "shell") or (status is None and state == "working"):
        return Status.WORKING, ""
    if status == "idle":
        return Status.IDLE, ""
    if state in ("done", "failed", "stopped"):
        return Status.IDLE, state
    return Status.UNKNOWN, one_line(status or state)


def parse(entries: list[dict], home: Path) -> list[Session]:
    sessions = []
    for e in entries:
        status, detail = _status(e)
        path = transcript_path(e.get("sessionId"), home)
        started = e.get("startedAt")
        sessions.append(
            Session(
                tool="claude",
                session_id=e.get("sessionId"),
                pid=e.get("pid"),
                cwd=clean(e.get("cwd")),
                title=one_line(e.get("name")),
                status=status,
                detail=detail,
                last_activity=(mtime(path) if path else None) or (started / 1000 if started else None),
                background=e.get("kind") == "background",
                background_id=e.get("id"),
            )
        )
    return sessions


def collect(home: Path | None = None) -> list[Session]:
    home = home or Path.home()
    exe = binary()
    if not exe:
        return []
    result = subprocess.run(
        [exe, "agents", "--json"], capture_output=True, text=True, timeout=10
    )
    if result.returncode != 0:
        raise RuntimeError(one_line(result.stderr)[:200] or "claude agents --json 실패")
    return parse(json.loads(result.stdout), home)


def _text_blocks(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"
        )
    return ""


def _brief(tool_input: object) -> str:
    if isinstance(tool_input, dict):
        for name in ("description", "command", "file_path", "pattern", "query", "url"):
            if tool_input.get(name):
                return one_line(tool_input[name])[:120]
    return ""


def _messages(record: dict) -> list[Message]:
    if record.get("isSidechain") or record.get("isMeta"):
        return []
    message = record.get("message") if isinstance(record.get("message"), dict) else {}
    content = message.get("content")
    if record.get("type") == "user":
        text = clean(_text_blocks(content)).strip()
        # "<" 로 시작하는 것은 slash 명령, 알림 같은 내부 메시지
        return [Message("user", text)] if text and not text.startswith("<") else []
    out = []
    if record.get("type") == "assistant" and isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and clean(block.get("text")).strip():
                out.append(Message("assistant", clean(block["text"]).strip()))
            elif block.get("type") == "tool_use":
                out.append(Message("tool", one_line(f"{block.get('name')}  {_brief(block.get('input'))}")))
    return out


def history(session_id: str | None, limit: int = 40, home: Path | None = None) -> list[Message]:
    path = transcript_path(session_id, home or Path.home())
    if not path:
        return []
    found: list[Message] = []
    # 기록에는 아주 큰 줄이 섞여 있어, 부족하면 범위를 넓혀 다시 읽는다.
    for window in (512 * 1024, 4 * 1024 * 1024):
        found = []
        for record in tail_json(path, window):
            found[:0] = _messages(record)
            if len(found) >= limit:
                break
        if len(found) >= min(limit, 6):
            break
    return found[-limit:]
