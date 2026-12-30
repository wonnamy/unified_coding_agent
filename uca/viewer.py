"""tmux 밖 세션의 대화 기록을 오른쪽 화면에 보여준다 (읽기 전용)."""

from __future__ import annotations

import shutil
import signal
import sys
import termios
import time

from markdown_it import MarkdownIt
from rich.console import Console
from rich.markdown import Heading, Markdown
from rich.rule import Rule
from rich.text import Text

from .core import Message, history, transcript
from .view import TOOL_COLORS
from .core.model import mtime, one_line


class _Heading(Heading):
    LEVEL_ALIGN = {**Heading.LEVEL_ALIGN, "h1": "left"}


class _Markdown(Markdown):
    elements = {**Markdown.elements, "heading_open": _Heading}

    def __init__(self, text: str):
        super().__init__(text, code_theme="ansi_dark", hyperlinks=False)
        # 기본 parser 는 "<PID>" 같은 글자를 HTML 태그로 보고 지운다.
        parser = MarkdownIt("commonmark", {"html": False}).enable(["strikethrough", "table"])
        self.parsed = parser.parse(text)


def _hint(tool: str, live: bool) -> str:
    if live:
        return "마크다운 보기 (읽기 전용) · Alt+m 을 누르면 실제 화면"
    how = {
        "claude": " · 원래 창에서 /bg 를 입력하면 여기서 바로 쓸 수 있습니다",
        "agy": " · 목록에서 o 를 누른 뒤 원래 창을 종료하면 여기서 이어집니다",
    }.get(tool, "")
    return "읽기 전용" + how


def render(console: Console, title: str, cwd: str, tool: str, messages: list[Message], live: bool = False) -> None:
    console.print(Text(one_line(title), style="bold"))
    console.print(Text(one_line(cwd), style="dim"))
    console.print(Text(_hint(tool, live), style="yellow"))
    speaker = previous = None
    for m in messages:
        name, color = ("나", "cyan") if m.role == "user" else (tool, TOOL_COLORS.get(tool, "green"))
        if not (m.role == previous == "tool"):
            console.print()
        previous = m.role
        if name != speaker:
            console.print(Rule(Text(name, style=f"bold {color}"), align="left", style=color))
            speaker = name
        if m.role == "user":  # 붙여 넣은 로그나 코드의 줄바꿈이 합쳐지지 않게 그대로 둔다.
            console.print(Text(m.text[:4000]))
        elif m.role == "assistant":
            console.print(_Markdown(m.text[:20000]))
        else:
            console.print(Text("  ⏺ " + m.text, style="dim"), no_wrap=True, overflow="ellipsis")
    if not messages:
        console.print()
        console.print(Text("읽을 수 있는 대화 기록이 없습니다.", style="dim"))


def run(tool: str, session_id: str, title: str, cwd: str, live: bool = False) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if sys.stdin.isatty():  # 읽기 전용이므로 입력한 글자를 화면에 찍지 않는다.
        attributes = termios.tcgetattr(sys.stdin)
        attributes[3] &= ~(termios.ECHO | termios.ICANON)
        termios.tcsetattr(sys.stdin, termios.TCSANOW, attributes)
    shown = None
    while True:
        path = transcript(tool, session_id)
        state = (mtime(path) if path else None, shutil.get_terminal_size())
        if state != shown:
            sys.stdout.write("\x1b[H\x1b[2J\x1b[3J")  # 화면과 지난 스크롤을 지운다.
            render(Console(), title, cwd, tool, history(tool, session_id, limit=150), live)
            sys.stdout.flush()
            shown = state
        time.sleep(1)
