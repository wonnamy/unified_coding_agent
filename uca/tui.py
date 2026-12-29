"""왼쪽 세션 목록. 오른쪽 화면은 RightPane 이 맡는다."""

from __future__ import annotations

import os
from collections import Counter

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from . import view
from .core import Session, Snapshot, Status


def _alive(pid: int) -> bool:
    return os.path.exists(f"/proc/{pid}")


def _identity(session: Session) -> tuple[str, str | None]:
    return session.tool, session.session_id


class Sessions(OptionList):
    def on_resize(self) -> None:
        # 앱의 on_resize 때는 목록의 크기가 아직 안 바뀌었을 수 있다.
        self.app.relayout()


class SessionList(App):
    CSS = """
    #summary { height: auto; padding: 0 1; }
    #help { height: auto; padding: 0 1; color: $text-muted; }
    OptionList { height: 1fr; border: none; padding: 0; text-wrap: nowrap; text-overflow: ellipsis; }
    Toast { width: 1fr; max-width: 100%; }
    """
    BINDINGS = [
        ("q", "quit", "종료"),
        ("r", "reload", "새로고침"),
        ("o", "open", "tmux로 열기"),
        ("m", "markdown", "마크다운 보기"),
    ]
    HELP = (
        "↑↓ 선택  Enter 입력  Tab 전환", "Alt+m 마크다운  Alt+방향키 배치", "o 옮기기  r 새로고침  q 종료  ▣ 입력",
    )
    WIDE = 80  # 이 폭부터 세션을 한 줄로 보여준다

    def __init__(self, collect_fn, right, open_fn, interval: float = 2.0, alive_fn=_alive):
        super().__init__()
        self.collect_fn = collect_fn
        self.right = right  # show(session), focus()
        self.open_fn = open_fn
        self.interval = interval
        self.alive_fn = alive_fn
        self.sessions: dict[str, Session] = {}
        self.order: list[str] = []
        self.selected: str | None = None
        self.markdown = False  # 입력할 수 있는 세션도 마크다운 보기로 보여준다
        self.pending: dict[tuple, Session] = {}  # 원래 창이 끝나면 tmux 로 열 대화
        self._want: tuple | None = None  # tmux 에 나타나면 선택할 대화
        self._statuses: dict[str, Status] = {}
        self._collecting = False
        self._timer = None

    def compose(self) -> ComposeResult:
        yield Static("불러오는 중…", id="summary", markup=False)
        yield Sessions(id="sessions")
        yield Static(id="help", markup=False)

    def on_mount(self) -> None:
        self.query_one(OptionList).focus()
        self._help()
        self.action_reload()
        self.set_interval(self.interval, self.action_reload)

    # ---- 수집 ----

    def action_reload(self) -> None:
        if not self._collecting:  # 앞선 수집이 안 끝났으면 건너뛴다.
            self._collecting = True
            self._collect()

    @work(thread=True)
    def _collect(self) -> None:
        try:
            snapshot = self.collect_fn()
        except Exception as e:
            snapshot = Snapshot(errors=[str(e)])
        self.call_from_thread(self.apply, snapshot)

    def apply(self, snapshot: Snapshot) -> None:
        self._collecting = False
        self._announce(snapshot.sessions)
        self._open_pending(snapshot)
        self.sessions = {s.key: s for s in snapshot.sessions}
        if self._want:
            for s in snapshot.sessions:
                if _identity(s) == self._want and s.tmux:
                    self.selected, self._want = s.key, None
        self._fill([s.key for s in snapshot.sessions])
        self._summary(snapshot)
        self._show()

    def _announce(self, sessions: list[Session]) -> None:
        for s in sessions:
            before = self._statuses.get(s.key)
            if before is None or before == s.status:
                continue
            if s.status == Status.NEEDS_INPUT:
                message, severity = "입력이 필요합니다", "warning"
            elif before == Status.WORKING and s.status == Status.IDLE:
                message, severity = "작업이 끝났습니다", "information"
            else:
                continue
            self._say(f"{s.tool} · {view.project(s)}: {message}", severity)
        self._statuses = {s.key: s.status for s in sessions}

    def _say(self, message: str, severity: str = "information") -> None:
        self.notify(message, severity=severity, timeout=8, markup=False)

    # ---- 목록 ----

    def _prompt(self, s: Session) -> Text:
        label, style = view.STATUS[s.status]
        width = max(10, self.size.width - 4)  # 항목 여백과 스크롤바
        mark = "⏳ 원래 창 종료 대기 · " if _identity(s) in self.pending else "▣ " if view.typable(s) else "  "
        title = Text(mark + s.title, style="" if view.typable(s) else "dim")
        if self.size.width >= self.WIDE:
            cells = [
                (Text(label, style=style), 10),
                (Text(s.tool), 6),
                (Text(view.project(s)), 18),
                (title, width - 10 - 6 - 18 - 9 - 4),
                (Text(view.age(s.last_activity), style="dim"), 9),
            ]
            for cell, size in cells:
                cell.truncate(size, overflow="ellipsis", pad=True)
            return Text(" ").join(cell for cell, _ in cells)
        age = Text(view.age(s.last_activity) if width >= 30 else "", style="dim")
        first = Text.assemble((label, style), f"  {s.tool} · {view.project(s)}")
        first.truncate(width - age.cell_len - 1, overflow="ellipsis", pad=True)  # 시간은 오른쪽 끝에
        title.truncate(width, overflow="ellipsis")
        return Text.assemble(first, " ", age, "\n", title)

    def _fill(self, order: list[str]) -> None:
        options = self.query_one(OptionList)
        if order == self.order:
            for key in order:  # 순서가 그대로면 내용만 갱신해 스크롤 위치를 유지한다.
                options.replace_option_prompt(key, self._prompt(self.sessions[key]))
        else:
            row = options.highlighted or 0
            options.clear_options()
            options.add_options([Option(self._prompt(self.sessions[k]), id=k) for k in order])
            self.order = order
            if self.selected not in order:
                self.selected = order[min(row, len(order) - 1)] if order else None
        if self.selected in order and options.highlighted != order.index(self.selected):
            options.highlighted = order.index(self.selected)

    def _help(self) -> None:
        separator = "  " if self.size.width >= self.WIDE else "\n"
        self.query_one("#help", Static).update(separator.join(self.HELP))

    def on_resize(self) -> None:
        # 이 시점의 self.size 는 아직 예전 크기라서, 화면이 갱신된 뒤에 고친다.
        self.call_after_refresh(self._help)

    def relayout(self) -> None:
        """목록의 크기가 바뀌었다 (창 크기 변경, 좌우/상하 배치 전환)."""
        if self.order:
            # 목록이 항목 높이를 기억하고 있어서, 한 줄/두 줄이 바뀌면 새로 채워야 한다.
            order, self.order = self.order, []
            self._fill(order)
            self.call_after_refresh(self.query_one(OptionList).scroll_to_highlight)

    def _summary(self, snapshot: Snapshot) -> None:
        counts = Counter(s.status for s in snapshot.sessions)
        text = Text(f"세션 {len(snapshot.sessions)}")
        for status, (label, style) in view.STATUS.items():
            if counts[status]:
                text.append("  ")
                text.append(f"{label} {counts[status]}", style=style)
        for error in snapshot.errors:
            text.append(f"\n오류 {error}", style="bold red")
        self.query_one("#summary", Static).update(text)

    # ---- 선택과 오른쪽 화면 ----

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        key = event.option.id
        # 목록을 다시 채우는 동안 들어온 지난 이벤트는 버린다.
        if key not in self.sessions or event.option_index != event.option_list.highlighted:
            return
        if key != self.selected:
            self.selected = key
            # 방향키로 훑고 지나가는 세션에는 접속하지 않는다.
            if self._timer:
                self._timer.stop()
            self._timer = self.set_timer(0.25, self._show)

    def _show(self) -> None:
        try:
            self.right.show(self.sessions.get(self.selected or ""), self.markdown)
        except Exception as e:
            self._say(f"오른쪽 화면을 열지 못했습니다: {e}", "error")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        session = self.sessions.get(event.option.id or "")
        if not session:
            return
        self.selected = session.key
        if view.typable(session):
            self.markdown = False  # 입력하려면 실제 화면이어야 한다
        self._show()
        if view.typable(session):
            try:
                self.right.focus()
            except Exception as e:
                self._say(f"오른쪽 화면으로 가지 못했습니다: {e}", "error")
        else:
            self._say(f"이 세션은 읽기만 됩니다. {view.how_to_take_over(session)}")

    def action_markdown(self) -> None:
        self.markdown = not self.markdown
        session = self.sessions.get(self.selected or "")
        if session and not view.typable(session):
            self._say("읽기 전용 세션은 항상 마크다운 보기입니다.")
        self._show()

    # ---- tmux 로 옮기기 ----

    def action_open(self) -> None:
        session = self.sessions.get(self.selected or "")
        if not session:
            return
        identity = _identity(session)
        if view.typable(session):
            self._say("이미 입력할 수 있습니다. Enter 를 누르세요.")
        elif not view.agent_command(session):
            self._say("이 세션은 다시 여는 방법을 모릅니다.", "warning")
        elif identity in self.pending:
            del self.pending[identity]
            self._say("옮기기를 취소했습니다.")
        else:
            # 같은 대화를 두 프로세스가 돌리면 안 되므로, 원래 것이 끝난 뒤에 연다.
            self.pending[identity] = session
            self._say(f"{view.how_to_take_over(session, waiting=True)} (o 를 다시 누르면 취소)")
        self._fill(self.order)

    def _open_pending(self, snapshot: Snapshot) -> None:
        for identity, session in list(self.pending.items()):
            current = [s for s in snapshot.sessions if _identity(s) == identity]
            moved = next((s for s in current if view.typable(s)), None)
            if moved:  # 원래 창에서 /bg 를 했거나 직접 tmux 에서 다시 연 경우
                del self.pending[identity]
                self.selected = moved.key
                self._say("이제 오른쪽에서 입력할 수 있습니다.")
                continue
            unreadable = any(e.startswith(f"{session.tool}:") for e in snapshot.errors)
            if unreadable or current or (session.pid and self.alive_fn(session.pid)):
                continue
            del self.pending[identity]
            self._open(session)

    def _open(self, session: Session) -> None:
        try:
            name = self.open_fn(session)
        except Exception as e:
            self._say(f"tmux 에서 열지 못했습니다: {e}", "error")
            return
        self._want = _identity(session)
        self._say(f"tmux 세션 '{name}' 에서 이어 열었습니다.")
