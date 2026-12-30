from __future__ import annotations

import argparse
import dataclasses
import json
import shutil
import sys

from rich.console import Console
from rich.table import Table
from rich.text import Text

from . import view
from .core import collect


def _print_table(snapshot) -> None:
    console = Console()
    table = Table()
    # 열 6개의 좌우 여백 12, 세로 테두리 7
    for label, width in zip(view.LABELS, view.widths(console.width, 19)):
        table.add_column(label, width=width, overflow="ellipsis", no_wrap=True)
    for s in snapshot.sessions:
        label, style = view.STATUS[s.status]
        values = (view.project(s), s.title, view.age(s.last_activity), view.location(s))
        tool = Text(s.tool, style=view.TOOL_COLORS.get(s.tool, ""))
        table.add_row(Text(label, style=style), tool, *map(Text, values))
    console.print(table)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="uca", description="claude · agy · codex 세션 모니터")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--once", action="store_true", help="표를 한 번 출력하고 끝낸다")
    output.add_argument("--json", action="store_true", help="JSON 으로 한 번 출력하고 끝낸다")
    parser.add_argument("--interval", type=float, default=2.0, help="새로고침 간격(초), 기본 2")
    parser.add_argument("--tmux-socket", help="세션을 찾을 tmux 서버 이름 (tmux -L), 기본 서버면 생략")
    parser.add_argument("--ui-socket", default="uca-ui", help=argparse.SUPPRESS)
    # 화면 틀의 pane 안에서 쓰는 내부 옵션
    parser.add_argument("--list-pane", help=argparse.SUPPRESS)
    parser.add_argument("--view", nargs=2, metavar=("TOOL", "ID"), help=argparse.SUPPRESS)
    parser.add_argument("--title", default="", help=argparse.SUPPRESS)
    parser.add_argument("--cwd", default="", help=argparse.SUPPRESS)
    parser.add_argument("--live", action="store_true", help=argparse.SUPPRESS)
    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if args.interval < 0.5:
        parser.error("--interval 은 0.5 이상이어야 합니다")

    if args.once or args.json:
        snapshot = collect(args.tmux_socket)
        if args.json:
            print(json.dumps(dataclasses.asdict(snapshot), ensure_ascii=False, indent=2))
        else:
            _print_table(snapshot)
            for error in snapshot.errors:
                print(f"오류 {error}", file=sys.stderr)
        return 1 if snapshot.errors else 0

    if args.view:
        from . import viewer

        viewer.run(*args.view, args.title, args.cwd, args.live)
        return 0

    from . import frame

    if args.list_pane:
        from .tui import SessionList

        SessionList(
            lambda: collect(args.tmux_socket),
            frame.RightPane(args.ui_socket, args.list_pane, args.tmux_socket),
            lambda s: frame.open_in_tmux(s, args.tmux_socket),
            start_fn=lambda tool, cwd: frame.start_in_tmux(tool, cwd, args.tmux_socket),
            tools=list(frame.agents()),
            interval=args.interval,
        ).run()
        return 0

    if not shutil.which("tmux"):
        print("tmux 가 필요합니다.", file=sys.stderr)
        return 1
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("터미널에서 실행하세요. 출력만 필요하면 --once 를 쓰세요.", file=sys.stderr)
        return 1
    list_args = [f"--interval={args.interval}"]
    if args.tmux_socket:
        list_args.append(f"--tmux-socket={args.tmux_socket}")
    size = shutil.get_terminal_size()
    frame.launch(list_args, args.ui_socket, size.columns, size.lines)
    return 0  # launch 는 exec 로 넘어간다


if __name__ == "__main__":
    sys.exit(main())
