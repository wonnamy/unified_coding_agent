from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterator


class Status(str, Enum):
    NEEDS_INPUT = "needs_input"
    WORKING = "working"
    IDLE = "idle"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class TmuxPane:
    pane_id: str
    pane_pid: int
    session: str
    window: int
    pane: int

    @property
    def label(self) -> str:
        return f"{self.session}:{self.window}.{self.pane}"


@dataclass
class Session:
    tool: str  # claude | agy | codex
    session_id: str | None
    pid: int | None
    cwd: str
    title: str
    status: Status
    detail: str = ""  # 입력 대기 사유 등
    last_activity: float | None = None  # epoch seconds
    background: bool = False
    background_id: str | None = None
    tmux: TmuxPane | None = None
    forked_from: str | None = None  # 백그라운드로 옮기며 ID 가 바뀐 경우의 원래 대화

    @property
    def key(self) -> str:
        return f"{self.tool}:{self.session_id or '-'}:{self.pid or self.background_id or '-'}"


@dataclass
class Message:
    role: str  # user | assistant | tool
    text: str


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text: object) -> str:
    """외부에서 읽은 문자열의 제어 문자를 지운다 (터미널 escape 주입 방지)."""
    return _CONTROL.sub("", str(text or ""))


def one_line(text: object) -> str:
    return " ".join(clean(text).split())


def tail_json(path: Path, max_bytes: int) -> Iterator[dict]:
    """JSONL 파일 끝부분의 레코드를 최신 것부터 돌려준다."""
    with path.open("rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - max_bytes))
        data = f.read()
    lines = data.split(b"\n")
    if size > max_bytes:
        lines = lines[1:]  # 중간에서 잘린 첫 줄
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None
