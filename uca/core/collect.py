"""모든 도구의 세션을 모아 tmux 위치를 붙이고 정렬한다."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import agy, claude, codex, tmux
from .model import Message, Session, Status

_ORDER = {Status.NEEDS_INPUT: 0, Status.WORKING: 1, Status.IDLE: 2, Status.UNKNOWN: 3}


@dataclass
class Snapshot:
    sessions: list[Session] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def sort(sessions: list[Session]) -> list[Session]:
    return sorted(sessions, key=lambda s: (_ORDER[s.status], -(s.last_activity or 0), s.key))


def collect(tmux_socket: str | None = None, sources=None) -> Snapshot:
    snapshot = Snapshot()
    sources = sources or {"claude": claude.collect, "agy": agy.collect, "codex": codex.collect}
    found: dict[str, Session] = {}
    for name, source in sources.items():
        try:
            found.update((s.key, s) for s in source())
        except Exception as e:  # 한 도구가 실패해도 나머지는 보여준다.
            snapshot.errors.append(f"{name}: {e}")
    try:
        panes = tmux.list_panes(tmux_socket)
        for s in found.values():
            if s.pid and not s.background:  # 백그라운드 세션은 pane 이 아니라 attach 로 연다
                s.tmux = tmux.find_pane(s.pid, panes)
    except Exception as e:
        snapshot.errors.append(f"tmux: {e}")
    snapshot.sessions = sort(list(found.values()))
    return snapshot


def transcript(tool: str, session_id: str | None) -> Path | None:
    """대화 기록 파일. 아직 읽을 수 없는 도구는 None."""
    if tool == "claude":
        return claude.transcript_path(session_id, Path.home())
    if tool == "agy" and session_id:
        path = agy.transcript_path(session_id, Path.home())
        return path if path.exists() else None
    return None


def history(tool: str, session_id: str | None, limit: int = 40) -> list[Message]:
    reader = {"claude": claude.history, "agy": agy.history}.get(tool)
    return reader(session_id, limit) if reader else []
