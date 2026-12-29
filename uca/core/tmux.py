"""tmux pane 조회와 접속."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import procs
from .model import TmuxPane, clean

VIEW_PREFIX = "_uca_view"  # 오른쪽 화면이 붙을 때 만드는 임시 세션
_FORMAT = "#{pane_id}|#{pane_pid}|#{window_index}|#{pane_index}|#{session_name}"


def command(socket: str | None = None) -> list[str]:
    # -u: 로케일이 UTF-8 이 아니어도 한글 세션 이름이 깨지지 않게 한다.
    return ["tmux", "-u", *(["-L", socket] if socket else [])]


def parse_panes(output: str) -> list[TmuxPane]:
    panes = []
    for line in output.splitlines():
        parts = line.split("|", 4)
        if len(parts) != 5:
            continue
        pane_id, pane_pid, window, pane, session = parts
        panes.append(TmuxPane(pane_id, int(pane_pid), clean(session), int(window), int(pane)))
    return panes


def _run(args: list[str], socket: str | None) -> subprocess.CompletedProcess:
    # $TMUX 가 있으면 tmux 는 그 서버에 접속한다. 대시보드의 목록은 화면 틀 서버 안에서 돌기
    # 때문에, 지우지 않으면 사용자의 세션 대신 화면 틀을 조회하게 된다.
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    return subprocess.run(
        [*command(socket), *args], env=env,
        capture_output=True, text=True, errors="replace", timeout=5,
    )


def list_panes(socket: str | None = None) -> list[TmuxPane]:
    try:
        result = _run(["list-panes", "-a", "-F", _FORMAT], socket)
    except FileNotFoundError:
        return []
    if result.returncode != 0:
        err = result.stderr.strip()
        if "no server running" in err or "No such file or directory" in err:
            return []
        raise RuntimeError(err or "tmux list-panes 실패")
    return parse_panes(result.stdout)


def find_pane(pid: int, panes: list[TmuxPane], proc: Path = procs.PROC) -> TmuxPane | None:
    """pid 의 조상 중에 pane 의 첫 프로세스가 있으면 그 pane."""
    # 같은 pane 이 여러 세션에 보이면 임시 세션이 아닌 쪽을 쓴다 (뒤에 넣은 것이 남는다).
    ordered = sorted(panes, key=lambda p: not p.session.startswith(VIEW_PREFIX))
    by_pid = {p.pane_pid: p for p in ordered}
    seen: set[int] = set()
    while pid > 1 and pid not in seen:
        if pid in by_pid:
            return by_pid[pid]
        seen.add(pid)
        pid = procs.parent(pid, proc)
    return None
