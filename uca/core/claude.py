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
    if status == "busy" or (status is None and state == "working"):
        return Status.WORKING, ""
    if status in ("idle", "shell"):  # shell: 답변은 끝났고 백그라운드 셸만 떠 있다
        return Status.IDLE, ""
    if state in ("done", "failed", "stopped"):
        return Status.IDLE, state
    return Status.UNKNOWN, one_line(status or state)


def _json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _only_shell(entry: dict, home: Path) -> bool:
    """`claude agents --json` 은 셸만 남은 백그라운드 세션도 busy 로 알려 준다.

    세션별 기록에는 shell 로 남는다. 문서화되지 않은 내부 파일이다.
    """
    record = _json(config_dir(home) / "sessions" / f"{entry.get('pid')}.json")
    return record.get("status") == "shell" and record.get("sessionId") == entry.get("sessionId")


def _forked_from(entry: dict, roster: dict) -> str | None:
    """백그라운드로 옮기며 새 ID 가 생긴 대화의 원래 ID. 데몬의 내부 기록에서 읽는다."""
    try:
        launch = roster["workers"][entry["id"]]["dispatch"]["launch"]
        return Path(launch["sessionId"]).stem if launch["fork"] else None  # ID 또는 기록 파일 경로
    except (KeyError, TypeError):
        return None


def parse(entries: list[dict], home: Path) -> list[Session]:
    sessions = []
    roster = _json(config_dir(home) / "daemon" / "roster.json")
    for e in entries:
        if e.get("status") == "busy" and _only_shell(e, home):
            e = {**e, "status": "shell"}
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
                forked_from=_forked_from(e, roster),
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
