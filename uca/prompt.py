"""세션의 입력창에 `/rename` 을 대신 쳐 넣는다 (claude, agy).

승인창에 Enter 가 눌리거나 쓰던 글이 모델에게 전송되면 안 되므로, 화면에서 빈 입력창이
확인될 때만 치고, 친 글이 입력창에 들어간 것을 보고 나서 Enter 를 누른다.
"""

from __future__ import annotations

import re
import time

from .core import tmux
from .core.model import one_line

MARKERS = {"claude": "❯", "agy": ">"}  # 입력창 맨 앞의 표시. 입력창은 위아래가 가로줄이다.
_ESCAPE = re.compile(r"(\x1b\[[0-9;:?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\))")


def _style(params: str, dim: bool, grey: bool) -> tuple[bool, bool]:
    parts = iter(params.split(";"))
    for part in parts:
        code = int(part.split(":")[0] or 0)
        if code == 0:
            dim = grey = False
        elif code in (2, 22):
            dim = code == 2
        elif code == 90:
            grey = True
        elif 30 <= code <= 39 or 91 <= code <= 97:
            grey = False
        if code in (38, 48, 58) and ":" not in part:  # 확장 색의 값은 건너뛴다
            for _ in range(3 if next(parts, "") == "2" else 1):
                next(parts, None)
    return dim, grey


def _lines(screen: str) -> list[tuple[str, str]]:
    """capture-pane -e 의 출력을 줄마다 (전체 글, 흐린 안내 문구를 공백으로 바꾼 글) 로 나눈다."""
    lines, dim, grey = [], False, False
    for line in screen.split("\n"):
        full = solid = ""
        for index, part in enumerate(_ESCAPE.split(line)):
            if index % 2:
                if part.startswith("\x1b[") and part.endswith("m"):
                    dim, grey = _style(part[2:-1], dim, grey)
            else:
                full += part
                solid += " " * len(part) if dim or grey else part
        lines.append((full, solid))
    return lines


def _below_rule(lines: list[tuple[str, str]], row: int) -> bool:
    return 0 < row < len(lines) and lines[row - 1][0].startswith("──")


def is_empty(screen: str, cursor: tuple[int, int], marker: str) -> bool:
    """커서가 아무것도 쓰지 않은 한 줄짜리 입력창에 있다."""
    lines, (column, row) = _lines(screen), cursor
    if column != 2 or not (_below_rule(lines, row) and row + 1 < len(lines)):
        return False
    full, solid = lines[row]
    return (lines[row + 1][0].startswith("──") and full.startswith(marker)
            and not solid[len(marker):].strip())


def _has_command(screen: str, marker: str) -> bool:
    lines = _lines(screen)
    return any(
        _below_rule(lines, row) and full.replace("\xa0", " ").startswith(f"{marker} /rename ")
        for row, (full, _) in enumerate(lines)
    )


def _tmux(socket: str | None, *args: str) -> str:
    result = tmux.run(list(args), socket)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"tmux {args[0]} 실패")
    return result.stdout


def rename(
    socket: str | None, pane_id: str, tool: str, name: str,
    wait: float = 1.0, ready=lambda: True,
) -> None:
    """socket 서버의 pane 에서 도는 tool 에 `/rename name` 을 보낸다.

    wait 초 안에 빈 입력창이 안 나타나면 RuntimeError. ready 는 pane 이 아직 그 세션을
    보여주고 있는지 묻는다.
    """
    marker = MARKERS[tool]
    deadline = time.monotonic() + wait

    def screen() -> str:
        return _tmux(socket, "capture-pane", "-p", "-e", "-t", pane_id)

    def state() -> list[int]:
        return [int(v) for v in _tmux(socket, "display-message", "-p", "-t", pane_id,
                                      "#{pane_in_mode} #{cursor_x} #{cursor_y}").split()]

    while True:
        scrolled, column, row = state()
        if scrolled:  # 스크롤해 둔 화면에서는 키가 세션에 가지 않는다
            _tmux(socket, "send-keys", "-t", pane_id, "-X", "cancel")
        elif ready() and is_empty(screen(), (column, row), marker):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("빈 입력창이 아니라서 보내지 않았습니다. 쓰던 글이나 승인창을 정리하세요.")
        time.sleep(0.2)

    text = f"/rename {one_line(name)[:100]}"
    if text.endswith(";"):
        text = text[:-1] + "\\;"  # tmux 는 끝의 ";" 를 명령 구분자로 본다
    _tmux(socket, "send-keys", "-t", pane_id, "-l", "--", text)
    time.sleep(0.3)  # 바로 Enter 를 보내면 붙여넣기로 보고 줄바꿈이 될 수 있다
    if not (ready() and _has_command(screen(), marker)):
        raise RuntimeError("입력창에 글이 들어가지 않아 Enter 를 누르지 않았습니다. 세션 화면을 확인하세요.")
    _tmux(socket, "send-keys", "-t", pane_id, "Enter")
