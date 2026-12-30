"""화면에 쓰는 표시 문자열 (터미널 표와 --once 출력이 함께 쓴다)."""

from __future__ import annotations

import os
import re
import time

from .core import Session, Status

STATUS = {
    Status.NEEDS_INPUT: ("입력 필요", "bold red"),
    Status.WORKING: ("작업 중", "bold yellow"),
    Status.IDLE: ("대기", "green"),
    Status.UNKNOWN: ("알 수 없음", "dim"),
}

# 이름 색(blue, magenta)은 테마에 따라 보라나 빨강이 되므로 값으로 지정한다.
TOOL_COLORS = {"claude": "#d97757", "agy": "#4285f4", "codex": "#b57edc"}


COLUMNS = ("status", "tool", "project", "title", "age", "location")
LABELS = ("상태", "도구", "프로젝트", "제목", "활동", "위치")


def widths(total: int, overhead: int) -> tuple[int, ...]:
    """COLUMNS 순서의 열 너비. overhead 는 여백과 테두리가 차지하는 칸 수."""
    status, tool, age_, where = 10, 6, 9, 16 if total >= 100 else 10
    rest = max(28, total - overhead - status - tool - age_ - where)
    name = min(30, max(12, rest * 2 // 5))
    return status, tool, name, rest - name, age_, where


def age(timestamp: float | None, now: float | None = None) -> str:
    if not timestamp:
        return "-"
    seconds = max(0, (now or time.time()) - timestamp)
    for limit, unit, name in ((60, 1, "초"), (3600, 60, "분"), (86400, 3600, "시간")):
        if seconds < limit:
            return f"{int(seconds // unit)}{name} 전"
    return f"{int(seconds // 86400)}일 전"


def project(session: Session) -> str:
    return os.path.basename(session.cwd.rstrip("/")) or session.cwd or "-"


def location(session: Session) -> str:
    if session.tmux:
        return session.tmux.label
    return "백그라운드" if session.background else "-"


def typable(session: Session) -> bool:
    """오른쪽 화면에서 바로 입력할 수 있는 세션."""
    return bool(session.tmux) or bool(session.background and session.background_id)


def has_history(session: Session) -> bool:
    """마크다운으로 보여줄 대화 기록이 있는 세션."""
    return session.tool in ("claude", "agy") and bool(session.session_id)


def agent_command(session: Session) -> list[str] | None:
    """이 대화를 다시 여는 명령."""
    if session.background and session.background_id:
        return ["claude", "attach", session.background_id]
    if not session.session_id:
        return None
    if session.tool == "claude":
        return ["claude", "--resume", session.session_id]
    if session.tool == "agy":
        return ["agy", f"--conversation={session.session_id}"]
    return None


def how_to_take_over(session: Session, waiting: bool = False) -> str:
    """읽기 전용 세션을 여기서 쓰는 방법. waiting 은 o 를 누른 뒤."""
    close = "원래 창을 종료하면 여기서 이어집니다" if waiting else "o 를 누른 뒤 원래 창을 종료하면 이어집니다"
    if session.tool == "claude":
        return f"원래 창에서 /bg 를 입력하면 작업을 멈추지 않고 옮겨집니다. 또는 {close}."
    return f"{close}."


def tmux_name(session: Session) -> str:
    return re.sub(r"[^\w-]", "_", project(session)) or session.tool
