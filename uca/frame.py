"""tmux 로 만드는 좌우 화면: 왼쪽은 세션 목록, 오른쪽은 선택한 세션.

사용자의 tmux 와 섞이지 않도록 전용 서버(-L uca-ui)를 쓴다. 오른쪽에는 tmux 클라이언트가
실제 세션에 접속하므로 입력, 색, 한글, 승인창이 그대로 동작한다.
"""

from __future__ import annotations

import itertools
import os
import shlex
import shutil
import subprocess
import sys

from . import prompt, view
from .core import Session, Status, claude, tmux
from .core.model import TmuxPane

UI_SESSION = "uca"
_SELF = [sys.executable, "-P", "-m", "uca"]  # -P: 현재 폴더의 모듈을 읽지 않는다


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}


def _ui_command(ui_socket: str) -> list[str]:
    # -f /dev/null: 화면 틀에는 사용자의 tmux 설정을 적용하지 않는다.
    return ["tmux", "-u", "-L", ui_socket, "-f", "/dev/null"]


def ui(ui_socket: str, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        [*_ui_command(ui_socket), *args], env=_env(), capture_output=True, text=True, timeout=5
    )
    if check and result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"tmux {args[0]} 실패")
    return result.stdout.strip() if result.returncode == 0 else ""


OPTIONS = [
    ("set-option", "-g", "status", "off"),
    ("set-option", "-g", "mouse", "on"),
    # 틀의 prefix 를 없애 Ctrl+b 등 모든 키가 오른쪽 세션으로 간다.
    ("set-option", "-g", "prefix", "None"),
    ("set-option", "-g", "prefix2", "None"),
    ("set-option", "-s", "escape-time", "10"),
    ("set-option", "-g", "default-terminal", "tmux-256color"),
    ("set-option", "-as", "terminal-features", ",*:RGB"),
    ("set-option", "-s", "extended-keys", "on"),
    ("set-option", "-g", "focus-events", "on"),
    # BTab 은 Shift+Tab. Ctrl+Tab 은 GNOME 터미널이 Tab 과 똑같이 보내서 쓸 수 없다.
    ("bind-key", "-n", "BTab", "select-pane", "-t", ":.+"),
    ("bind-key", "-n", "M-i", "send-keys", "BTab"),  # 세션에 Shift+Tab 을 보낼 때
]


LIST_WIDTH = "30%"  # 좌우 배치에서 목록 : 세션 = 3 : 7
LIST_HEIGHT = "40%"  # 상하 배치


def layout_bindings(list_pane: str, right_pane: str) -> list[tuple[str, ...]]:
    """Alt+방향키: 방향은 목록이 놓일 위치. 좌우면 좌우 분할, 상하면 상하 분할."""
    width, height = LIST_WIDTH, LIST_HEIGHT
    bindings = []
    for key, split, axis, size in (
        ("M-Left", "-h -b", "-x", width),
        ("M-Right", "-h", "-x", width),
        ("M-Up", "-v -b", "-y", height),
        ("M-Down", "-v", "-y", height),
    ):
        resize = f"resize-pane -t {list_pane} {axis} {size}"
        # 크기는 옮긴 뒤에 다시 잡는다. join-pane 의 비율은 창이 아니라 대상 pane 기준이다.
        # ";" 앞의 공백이 필요하다. "%1;" 은 tmux 가 구문 오류로 본다.
        move = (f"join-pane -d {split} -s {list_pane} -t {right_pane} ; {resize} ; "
                f"set-hook -g window-resized '{resize}'")
        # 옮기면 포커스가 바뀌므로, 누를 때 있던 pane 으로 되돌린다.
        bindings.append((
            "bind-key", "-n", key, "if-shell", "-F", f"#{{==:#{{pane_id}},{list_pane}}}",
            f"{move} ; select-pane -t {list_pane}", f"{move} ; select-pane -t {right_pane}",
        ))
    return bindings


def rename_binding(list_pane: str) -> tuple[str, ...]:
    """F2: 세션에 입력하는 중에도 목록의 이름 바꾸기를 연다. 끝나면 돌아오도록 표시해 둔다."""
    return (
        "bind-key", "-n", "F2", "if-shell", "-F", f"#{{==:#{{pane_id}},{list_pane}}}",
        "send-keys F2",
        f"set-option -g @uca_back 1 ; send-keys -t {list_pane} F2 ; select-pane -t {list_pane}",
    )


def launch(list_args: list[str], ui_socket: str, columns: int, lines: int) -> None:
    """화면 틀을 만들고(이미 있으면 그대로) 접속한다. 돌아오지 않는다."""
    exists = subprocess.run(
        [*_ui_command(ui_socket), "has-session", "-t", f"={UI_SESSION}"],
        env=_env(), capture_output=True,
    ).returncode == 0
    if not exists:
        right = ui(ui_socket, "start-server", ";", "set-option", "-g", "history-limit", "20000", ";",
                   "new-session", "-d", "-s", UI_SESSION, "-x", str(columns),
                   "-y", str(lines), "-P", "-F", "#{pane_id}", "exec sleep infinity")
        for option in OPTIONS:
            ui(ui_socket, *option)
        command = shlex.join([*_SELF, f"--list-pane={right}", f"--ui-socket={ui_socket}", *list_args])
        # 목록이 끝나면 틀 전체를 닫는다. 오류로 끝나면 내용을 볼 수 있게 기다린다.
        script = (
            f"{command} || {{ echo; echo '목록 화면이 오류로 끝났습니다. Enter 로 닫기'; read _; }}; "
            f"{shlex.join(['tmux', '-L', ui_socket, 'kill-server'])}"
        )
        left = ui(ui_socket, "split-window", "-h", "-b", "-l", LIST_WIDTH, "-t", right,
                  "-P", "-F", "#{pane_id}", script)
        ui(ui_socket, "set-hook", "-g", "window-resized", f"resize-pane -t {left} -x {LIST_WIDTH}")
        for binding in [*layout_bindings(left, right), rename_binding(left)]:
            ui(ui_socket, *binding)
        # 세션에 입력하는 중에도 마크다운 보기를 바꿀 수 있게 목록으로 넘긴다.
        ui(ui_socket, "bind-key", "-n", "M-m", "send-keys", "-t", left, "m")
    os.execvpe("tmux", [*_ui_command(ui_socket), "attach-session", "-t", f"={UI_SESSION}"], _env())


def right_command(
    session: Session | None, target_socket: str | None, view_name: str, markdown: bool = False
) -> str:
    """오른쪽 pane 에서 실행할 shell 명령."""
    if session is None:
        return "echo '실행 중인 세션이 없습니다.'; exec sleep infinity"
    markdown = markdown and view.has_history(session)
    if session.tmux and not markdown:
        pane = session.tmux
        # 원래 세션과 창을 공유하는 임시 세션에 붙어, 다른 터미널이 보는 창은 바뀌지 않게 한다.
        first, *rest = [
            ["new-session", "-t", f"={pane.session}", "-s", view_name],
            ["set-option", "destroy-unattached", "on"],
            ["set-option", "status", "off"],
            ["set-option", "mouse", "on"],
            ["select-window", "-t", f":{pane.window}"],
            ["select-pane", "-t", pane.pane_id],
        ]
        command = shlex.join(["env", "-u", "TMUX", "-u", "TMUX_PANE", *tmux.command(target_socket), *first])
        command += "".join(" \\; " + shlex.join(part) for part in rest)
        closed = "세션 화면이 닫혔습니다. 목록에서 Enter 를 누르면 다시 엽니다."
    elif view.typable(session) and not markdown:
        # 백그라운드 세션: attach 는 접속만 하므로, 화면을 닫아도 세션은 계속 돈다.
        command = shlex.join(view.agent_command(session))
        closed = "접속이 끝났습니다. 세션은 백그라운드에 남습니다. 목록에서 Enter 를 누르면 다시 붙습니다."
    else:
        command = shlex.join([*_SELF, "--view", session.tool, session.session_id or "-",
                              f"--title={session.title}", f"--cwd={session.cwd}",
                              *(["--live"] if view.typable(session) else [])])
        closed = "기록 보기가 끝났습니다. 목록에서 Enter 를 누르면 다시 엽니다."
    return f"{command}; echo; echo {shlex.quote(closed)}; exec sleep infinity"


class RightPane:
    def __init__(self, ui_socket: str, pane_id: str, target_socket: str | None = None):
        self.ui_socket = ui_socket
        self.pane_id = pane_id
        self.target_socket = target_socket
        self._target: tuple | None = None
        self._serial = itertools.count(1)

    def show(self, session: Session | None, markdown: bool = False) -> None:
        live = session is not None and view.typable(session) and not (markdown and view.has_history(session))
        if session is None:
            target: tuple = ("none",)
        elif not live:
            target = ("view", session.tool, session.session_id, view.typable(session))
        elif session.tmux:
            target = ("tmux", session.tmux.pane_id)
        else:
            target = ("attach", session.background_id)
        if target == self._target and self._running():
            return
        name = f"{tmux.VIEW_PREFIX}_{os.getpid()}_{next(self._serial)}"
        ui(self.ui_socket, "respawn-pane", "-k", "-t", self.pane_id,
           right_command(session, self.target_socket, name, markdown))
        self._target = target

    def focus(self) -> None:
        ui(self.ui_socket, "select-pane", "-t", self.pane_id)

    def rename(self, session: Session, name: str) -> None:
        if session.tmux:
            prompt.rename(self.target_socket, session.tmux.pane_id, session.tool, name)
            return
        # 백그라운드 세션은 오른쪽 pane 에서 도는 claude attach 에 친다. 뜰 때까지 기다린다.
        target = ("attach", session.background_id)
        prompt.rename(self.ui_socket, self.pane_id, session.tool, name, wait=10,
                      ready=lambda: self._target == target)

    def take_back(self) -> bool:
        """F2 를 세션 화면에서 눌렀으면 True. 한 번 읽으면 지워진다."""
        back = ui(self.ui_socket, "show-options", "-gqv", "@uca_back", check=False) == "1"
        if back:
            ui(self.ui_socket, "set-option", "-gu", "@uca_back", check=False)
        return back

    def _running(self) -> bool:
        current = ui(self.ui_socket, "display-message", "-p", "-t", self.pane_id,
                     "#{pane_current_command}", check=False)
        return current != "sleep"


def agents() -> dict[str, str]:
    """새 창에서 띄울 수 있는 도구와 실행 파일."""
    found = {"claude": claude.binary(), "agy": shutil.which("agy"), "codex": shutil.which("codex")}
    return {tool: path for tool, path in found.items() if path}


def _new_session(command: list[str], cwd: str, stem: str, target_socket: str | None) -> TmuxPane:
    """command 를 사용자의 tmux 서버에 새 세션으로 띄운다."""
    taken = {p.session for p in tmux.list_panes(target_socket)}
    name = stem
    for number in itertools.count(2):
        if name not in taken:
            break
        name = f"{stem}-{number}"
    # 실행에 실패하면 창이 바로 사라지지 않고 오류를 볼 수 있게 한다.
    script = f"{shlex.join(command)} || {{ echo; echo '실행에 실패했습니다. Enter 로 닫기'; read _; }}"
    result = subprocess.run(
        [*tmux.command(target_socket), "new-session", "-d", "-P", "-F", tmux.FORMAT,
         "-s", name, "-c", cwd, script],
        env=_env(), capture_output=True, text=True, errors="replace", timeout=10,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "tmux new-session 실패")
    return tmux.parse_panes(result.stdout)[0]


def open_in_tmux(session: Session, target_socket: str | None = None) -> str:
    """대화를 사용자의 tmux 서버에 새 세션으로 연다. 세션 이름을 돌려준다."""
    agent = view.agent_command(session)
    if not agent:
        raise ValueError("다시 여는 방법을 모르는 세션입니다")
    return _new_session(agent, session.cwd, view.tmux_name(session), target_socket).session


def start_in_tmux(tool: str, cwd: str, target_socket: str | None = None) -> Session:
    """cwd 에서 tool 을 새로 띄운다. 수집에 잡히기 전까지 목록에 둘 임시 항목을 돌려준다."""
    session = Session(tool, None, None, cwd, "(새 창)", Status.UNKNOWN)
    session.tmux = _new_session([agents()[tool]], cwd, view.tmux_name(session), target_socket)
    session.pid = session.tmux.pane_pid
    return session
