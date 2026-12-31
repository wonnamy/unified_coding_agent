"""왼쪽 세션 목록. 오른쪽 화면은 RightPane 이 맡는다."""

from __future__ import annotations

import os
from collections import Counter

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from . import view
from .core import Session, Snapshot, Status
from .core.model import one_line


_PLACEHOLDERS = {"(새 창)", "(새 대화)", "(열린 대화 없음)", "(codex)"}  # 제목이 아직 없을 때


def _alive(pid: int) -> bool:
    return os.path.exists(f"/proc/{pid}")


def _identity(session: Session) -> tuple[str, str | None]:
    return session.tool, session.session_id


def _show_end(field: Input) -> None:
    """전체를 선택한 채 끝이 보이게 한다. 크기가 정해지기 전에는 스크롤되지 않는다."""
    field.action_end()
    field.select_all()


def _continues(session: Session, identity: tuple) -> bool:
    """identity 의 대화가 새 ID 로 옮겨 간 세션."""
    return bool(session.forked_from) and (session.tool, session.forked_from) == identity


class Sessions(OptionList):
    def on_resize(self) -> None:
        # 앱의 on_resize 때는 목록의 크기가 아직 안 바뀌었을 수 있다.
        self.app.relayout()


class NewWindow(ModalScreen):
    """새 창에서 띄울 도구와 폴더를 고른다. 결과는 (도구, 폴더), 취소하면 None."""

    # 입력칸에 포커스를 둔 채 ↑↓ 로 도구를 고른다.
    BINDINGS = [
        ("escape", "dismiss(None)", "취소"),
        ("up", "move(-1)", "이전 도구"),
        ("down", "move(1)", "다음 도구"),
    ]

    def __init__(self, tools: list[str], tool: str | None, folder: str):
        super().__init__()
        self.tools = tools
        self.tool = tool if tool in tools else tools[0]
        self.folder = folder

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("새 창  ↑↓ 도구", markup=False)
            yield OptionList(*(Option(Text(t, style=view.TOOL_COLORS.get(t, ""))) for t in self.tools))
            folder = Input(self.folder)
            folder.border_title = "폴더"
            yield folder
            yield Static("Enter 열기  Esc 취소", markup=False)

    def on_mount(self) -> None:
        tools = self.query_one(OptionList)
        tools.can_focus = False
        tools.highlighted = self.tools.index(self.tool)
        folder = self.query_one(Input)
        folder.focus()  # 전체가 선택되어, 바로 치면 새 경로가 되고 → 를 누르면 이어 쓴다.
        self.call_after_refresh(_show_end, folder)

    def action_move(self, step: int) -> None:
        tools = self.query_one(OptionList)
        tools.highlighted = (tools.highlighted + step) % len(self.tools)

    # 앱의 세션 목록 처리기로 넘어가지 않게 한다.
    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        folder = os.path.abspath(os.path.expanduser(event.value.strip() or "."))
        if not os.path.isdir(folder):
            self.notify(f"폴더가 없습니다: {folder}", severity="error", markup=False)
            return
        self.dismiss((self.tools[self.query_one(OptionList).highlighted], folder))


class Rename(ModalScreen):
    """세션의 새 이름을 받는다. 결과는 이름, 취소하거나 비우면 None."""

    BINDINGS = [("escape", "dismiss(None)", "취소")]

    def __init__(self, current: str):
        super().__init__()
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("이름 바꾸기", markup=False)
            yield Input(self.current)
            yield Static("Enter 바꾸기  Esc 취소", markup=False)

    def on_mount(self) -> None:
        field = self.query_one(Input)
        field.focus()
        self.call_after_refresh(_show_end, field)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(one_line(event.value) or None)


class SessionList(App):
    CSS = """
    #summary { height: auto; padding: 0 1; }
    #help { height: auto; padding: 0 1; color: $text-muted; }
    OptionList { height: 1fr; border: none; padding: 0; text-wrap: nowrap; text-overflow: ellipsis; }
    Toast { width: 1fr; max-width: 100%; }
    NewWindow, Rename { align: center middle; }
    NewWindow > Vertical, Rename > Vertical { height: auto; border: round $accent; padding: 0 1; background: $surface; }
    NewWindow OptionList { height: auto; background: $surface; }
    NewWindow Input, Rename Input { padding: 0 1; }
    """
    BINDINGS = [
        ("q", "quit", "종료"),
        ("r", "reload", "새로고침"),
        ("n", "new", "새 창"),
        ("f2", "rename", "이름 바꾸기"),
        ("o", "open", "tmux로 열기"),
        ("m", "markdown", "마크다운 보기"),
    ]
    HELP = (
        "↑↓ 선택  Enter 입력  Shift+Tab 전환", "Alt+m 마크다운  Alt+방향키 배치",
        "n 새 창  o 옮기기  r 새로고침", "F2 이름  q 종료  ▣ 입력",
    )
    WIDE = 80  # 이 폭부터 세션을 한 줄로 보여준다

    def __init__(
        self, collect_fn, right, open_fn, interval: float = 2.0, alive_fn=_alive,
        start_fn=None, tools: list[str] = (),
    ):
        super().__init__()
        self.collect_fn = collect_fn
        self.right = right  # show(session), focus()
        self.open_fn = open_fn
        self.start_fn = start_fn  # (도구, 폴더) 로 새 창을 띄우고 임시 Session 을 돌려준다
        self.tools = list(tools)
        self.starting: dict[str, Session] = {}  # 새로 띄웠지만 아직 수집에 안 잡힌 창 (pane id 별)
        self.interval = interval
        self.alive_fn = alive_fn
        self.sessions: dict[str, Session] = {}
        self.order: list[str] = []
        self.selected: str | None = None
        self.markdown = False  # 입력할 수 있는 세션도 마크다운 보기로 보여준다
        self.pending: dict[tuple, Session] = {}  # 원래 창이 끝나면 tmux 로 열 대화
        self._old_forks: dict[tuple, set] = {}  # o 를 누를 때 이미 있던 사본
        self._ended: set[tuple] = set()  # 원래 창이 끝난 것을 한 번 본 대화
        self._want: tuple | None = None  # tmux 에 나타나면 선택할 대화
        self._statuses: dict[str, Status] = {}
        self._collecting = False
        self._timer = None

    def compose(self) -> ComposeResult:
        yield Static("불러오는 중…", id="summary", markup=False)
        yield Sessions(id="sessions")
        yield Static(id="help", markup=False)

    def on_mount(self) -> None:
        # 창이 떠 있는 동안 app.query_one 은 그 창을 뒤지므로, 위젯을 잡아 둔다.
        self.list_view = self.query_one(Sessions)
        self.summary_line = self.query_one("#summary", Static)
        self.help_line = self.query_one("#help", Static)
        self.list_view.focus()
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
        sessions = self._with_starting(snapshot.sessions)
        self.sessions = {s.key: s for s in sessions}
        if self._want:
            for s in snapshot.sessions:
                if _identity(s) == self._want and s.tmux:
                    self.selected, self._want = s.key, None
        self._fill([s.key for s in sessions])
        self._summary(sessions, snapshot.errors)
        self._show()

    def _with_starting(self, found: list[Session]) -> list[Session]:
        """새 창은 수집에 잡히기 전에도 목록에 둔다. 시작할 때 뜨는 승인창에 답해야 한다."""
        for pane_id, placeholder in list(self.starting.items()):
            real = next((s for s in found if s.tmux and s.tmux.pane_id == pane_id), None)
            if real:
                del self.starting[pane_id]
                if self.selected == placeholder.key:
                    self.selected = real.key
            elif not self.alive_fn(placeholder.pid):
                del self.starting[pane_id]
        return [*self.starting.values(), *found]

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
        tool = Text(s.tool, style=view.TOOL_COLORS.get(s.tool, ""))
        mark = "⏳ 원래 창 종료 대기 · " if _identity(s) in self.pending else "▣ " if view.typable(s) else "  "
        title = Text(mark + s.title, style="" if view.typable(s) else "dim")
        if self.size.width >= self.WIDE:
            cells = [
                (Text(label, style=style), 10),
                (tool, 6),
                (Text(view.project(s)), 18),
                (title, width - 10 - 6 - 18 - 9 - 4),
                (Text(view.age(s.last_activity), style="dim"), 9),
            ]
            for cell, size in cells:
                cell.truncate(size, overflow="ellipsis", pad=True)
            return Text(" ").join(cell for cell, _ in cells)
        age = Text(view.age(s.last_activity) if width >= 30 else "", style="dim")
        first = Text.assemble((label, style), "  ", tool, f" · {view.project(s)}")
        first.truncate(width - age.cell_len - 1, overflow="ellipsis", pad=True)  # 시간은 오른쪽 끝에
        title.truncate(width, overflow="ellipsis")
        return Text.assemble(first, " ", age, "\n", title)

    def _fill(self, order: list[str]) -> None:
        options = self.list_view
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
        self.help_line.update(separator.join(self.HELP))

    def on_resize(self) -> None:
        # 이 시점의 self.size 는 아직 예전 크기라서, 화면이 갱신된 뒤에 고친다.
        self.call_after_refresh(self._help)

    def relayout(self) -> None:
        """목록의 크기가 바뀌었다 (창 크기 변경, 좌우/상하 배치 전환)."""
        if self.order:
            # 목록이 항목 높이를 기억하고 있어서, 한 줄/두 줄이 바뀌면 새로 채워야 한다.
            order, self.order = self.order, []
            self._fill(order)
            self.call_after_refresh(self.list_view.scroll_to_highlight)

    def _summary(self, sessions: list[Session], errors: list[str]) -> None:
        counts = Counter(s.status for s in sessions)
        text = Text(f"세션 {len(sessions)}")
        for status, (label, style) in view.STATUS.items():
            if counts[status]:
                text.append("  ")
                text.append(f"{label} {counts[status]}", style=style)
        for error in errors:
            text.append(f"\n오류 {error}", style="bold red")
        self.summary_line.update(text)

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

    # ---- 새 창 ----

    def action_new(self) -> None:
        if isinstance(self.screen, NewWindow):
            return
        if not self.tools:
            self._say("띄울 수 있는 도구(claude, agy, codex)가 없습니다.", "warning")
            return
        session = self.sessions.get(self.selected or "")
        tool, folder = (session.tool, session.cwd) if session else (None, "")
        self.push_screen(NewWindow(self.tools, tool, folder or os.getcwd()), self._start)

    def _start(self, choice: tuple[str, str] | None) -> None:
        if not choice:
            return
        try:
            session = self.start_fn(*choice)
        except Exception as e:
            self._say(f"새 창을 열지 못했습니다: {e}", "error")
            return
        self.starting[session.tmux.pane_id] = session
        self.sessions[session.key] = session
        self.selected = session.key
        self.markdown = False
        self._fill([session.key, *self.order])
        self._show()
        try:
            self.right.focus()
        except Exception as e:
            self._say(f"오른쪽 화면으로 가지 못했습니다: {e}", "error")
        self.action_reload()

    # ---- 이름 바꾸기 ----

    def action_rename(self) -> None:
        back = self.right.take_back()  # 세션 화면에서 눌렀으면 끝난 뒤 돌아간다
        if isinstance(self.screen, ModalScreen):
            return
        session = self.sessions.get(self.selected or "")
        problem = self._why_not_rename(session) if session else "바꿀 세션이 없습니다."
        if problem:
            self._say(problem, "warning")
            if back:
                self.right.focus()
            return
        current = "" if session.title in _PLACEHOLDERS else session.title
        self.push_screen(Rename(current), lambda name: self._rename(session, current, name, back))

    def _why_not_rename(self, session: Session) -> str | None:
        if session.tool not in ("claude", "agy"):
            return f"{session.tool} 는 아직 이름 바꾸기를 지원하지 않습니다."
        if not view.typable(session):
            return "입력할 수 없는 세션입니다. 원래 창에서 /rename 하거나, o 로 옮긴 뒤 F2 를 누르세요."
        if session.status == Status.NEEDS_INPUT:
            return "답을 기다리는 중입니다. 먼저 답해 주세요."
        if session.tmux and any(
            s.key != session.key and s.tmux and s.tmux.pane_id == session.tmux.pane_id
            for s in self.sessions.values()
        ):
            return "이 창에는 대화가 여러 개라 어느 것이 바뀔지 모릅니다. 세션에서 /rename 하세요."
        return None

    def _rename(self, session: Session, current: str, name: str | None, back: bool) -> None:
        if not name or name == current:
            if back:
                self.right.focus()
            return
        if not session.tmux:  # 백그라운드 세션은 오른쪽에 띄운 화면에 친다
            self.selected, self.markdown = session.key, False
            self._show()
        self._send_rename(session, name, back)

    @work(thread=True)
    def _send_rename(self, session: Session, name: str, back: bool) -> None:
        try:
            self.right.rename(session, name)
        except Exception as e:
            self.call_from_thread(self._say, f"이름을 바꾸지 못했습니다: {e}", "warning")
        else:
            self.call_from_thread(self._say, f"이름을 바꿨습니다: {name}")
            self.call_from_thread(self.action_reload)
        if back:
            self.call_from_thread(self.right.focus)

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
            self._old_forks[identity] = {s.session_id for s in self.sessions.values() if _continues(s, identity)}
            self._ended.discard(identity)
            self._say(f"{view.how_to_take_over(session, waiting=True)} (o 를 다시 누르면 취소)")
        self._fill(self.order)

    def _open_pending(self, snapshot: Snapshot) -> None:
        for identity, session in list(self.pending.items()):
            current = [s for s in snapshot.sessions if _identity(s) == identity]
            moved = next((s for s in current if view.typable(s)), None)
            if not current:  # 백그라운드로 옮기면 ID 가 바뀔 수 있다. 그때는 다시 열면 안 된다.
                moved = next((s for s in snapshot.sessions if _continues(s, identity)
                              and view.typable(s) and s.session_id not in self._old_forks[identity]), None)
            if moved:  # 원래 창에서 /bg 를 했거나 직접 tmux 에서 다시 연 경우
                del self.pending[identity]
                self.selected = moved.key
                self._say("이제 오른쪽에서 입력할 수 있습니다.")
                continue
            unreadable = any(e.startswith(f"{session.tool}:") for e in snapshot.errors)
            if unreadable or current or (session.pid and self.alive_fn(session.pid)):
                self._ended.discard(identity)
                continue
            if identity not in self._ended:  # 옮겨 간 사본이 늦게 나타날 수 있어 한 번 더 본다.
                self._ended.add(identity)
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
