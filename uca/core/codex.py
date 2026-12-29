"""Codex CLI: 지금은 프로세스만 찾는다. 상태 판별은 아직 없고, 실제 codex 로 확인하지 않았다."""

from __future__ import annotations

from pathlib import Path

from . import procs
from .model import Session, Status, clean

_NOT_SESSIONS = {"app-server", "mcp", "mcp-server", "login", "logout"}


def collect(proc: Path = procs.PROC) -> list[Session]:
    sessions = []
    for pid in procs.pids(proc):
        if procs.comm(pid, proc) != "codex":
            continue
        args = procs.cmdline(pid, proc)
        if len(args) > 1 and args[1] in _NOT_SESSIONS:
            continue
        sessions.append(
            Session("codex", None, pid, clean(procs.cwd(pid, proc)), "(codex)", Status.UNKNOWN)
        )
    return sessions
