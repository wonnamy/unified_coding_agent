import os
import tempfile
import unittest

from textual.screen import ModalScreen
from textual.widgets import Input, OptionList

from uca import view
from uca.core import Session, Snapshot, Status
from uca.core.model import TmuxPane
from uca.tui import NewWindow, SessionList


def session(name, status, title="제목", pid=None, pane=None, tool="claude"):
    tmux = TmuxPane(pane, 1, "work", 0, 0) if pane else None
    return Session(tool, name, pid, f"/work/{name}", title, status, tmux=tmux)


class FakeRight:
    def __init__(self):
        self.shown, self.focused, self.markdown = [], 0, []
        self.renamed, self.back = [], False

    def show(self, session, markdown=False):
        self.shown.append(session.session_id if session else None)
        self.markdown.append(markdown)

    def focus(self):
        self.focused += 1

    def rename(self, session, name):
        self.renamed.append((session.session_id, name))

    def take_back(self):
        back, self.back = self.back, False
        return back


class SessionListTest(unittest.IsolatedAsyncioTestCase):
    def app(self, sessions):
        self.sessions, self.errors = sessions, []
        self.right, self.opened, self.alive = FakeRight(), [], set()
        self.started = []

        def start(tool, folder):
            self.started.append((tool, folder))
            new = session("new", Status.UNKNOWN, "(새 창)", pid=50, pane="%9", tool=tool)
            new.session_id = None
            return new

        return SessionList(
            lambda: Snapshot(list(self.sessions), list(self.errors)),
            self.right,
            lambda s: self.opened.append(s.session_id) or "work",
            interval=3600,
            alive_fn=lambda pid: pid in self.alive,
            start_fn=start,
            tools=["claude", "agy"],
        )

    async def settle(self, app, pilot, delay=0.4):
        await app.workers.wait_for_complete()
        await pilot.pause(delay)  # 선택 후 오른쪽 화면을 여는 지연보다 길게

    async def reload(self, app, pilot):
        app.action_reload()
        await self.settle(app, pilot)

    def messages(self, app):
        return [n.message for n in app._notifications]

    async def test_right_side_follows_selection(self):
        app = self.app([session("one", Status.WORKING, "[/bold] ["), session("two", Status.IDLE)])
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            self.assertEqual(self.right.shown[-1], "one")
            await pilot.press("down")
            await self.settle(app, pilot)
            self.assertEqual(self.right.shown[-1], "two")

            # "one" 의 작업이 끝나 순서가 바뀌어도 커서는 "two" 에 남는다.
            self.sessions = [session("two", Status.IDLE), session("one", Status.IDLE)]
            await self.reload(app, pilot)
            self.assertEqual(app.query_one(OptionList).highlighted, 0)
            self.assertEqual(self.right.shown[-1], "two")
            self.assertEqual(self.messages(app), ["claude · one: 작업이 끝났습니다"])

    async def test_one_line_per_session_when_wide(self):
        app = self.app([session("one", Status.IDLE, "긴 제목 " * 30)])
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            options = app.query_one(OptionList)
            self.assertEqual(options.get_option_at_index(0).prompt.plain.count("\n"), 1)
            await pilot.resize_terminal(120, 12)
            await self.settle(app, pilot)
            prompt = options.get_option_at_index(0).prompt
            self.assertNotIn("\n", prompt.plain)
            self.assertLessEqual(prompt.cell_len, 120)

    async def test_selection_stays_visible_after_the_list_shrinks(self):
        app = self.app([session(f"s{i:02}", Status.IDLE) for i in range(13)])
        async with app.run_test(size=(44, 36)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("end")
            for size in ((140, 14), (44, 36), (140, 14)):
                await pilot.resize_terminal(*size)
                await self.settle(app, pilot)
                options = app.query_one(OptionList)
                lines = 1 if size[0] >= 80 else 2
                top, height = options.scroll_offset.y, options.scrollable_content_region.height
                with self.subTest(size=size):
                    self.assertEqual(options.highlighted, 12)
                    self.assertGreaterEqual(12 * lines, top)
                    self.assertLessEqual(13 * lines, top + height)

    async def test_enter_focuses_only_tmux_sessions(self):
        app = self.app([session("in", Status.IDLE, pane="%1"), session("out", Status.IDLE)])
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(self.right.focused, 1)
            await pilot.press("down", "enter")
            await pilot.pause()
            self.assertEqual(self.right.focused, 1)
            self.assertIn("읽기만", self.messages(app)[-1])

    async def test_m_toggles_markdown_and_enter_returns_to_the_live_screen(self):
        app = self.app([session("in", Status.IDLE, pane="%1")])
        async with app.run_test(size=(44, 30)) as pilot:
            await self.settle(app, pilot)
            self.assertFalse(self.right.markdown[-1])
            await pilot.press("m")
            await pilot.pause()
            self.assertTrue(self.right.markdown[-1])
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual((self.right.markdown[-1], self.right.focused), (False, 1))

    async def test_open_waits_until_the_original_process_has_ended(self):
        app = self.app([session("a", Status.IDLE, pid=10)])
        self.alive = {10}
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("o")
            await self.reload(app, pilot)
            self.assertEqual(self.opened, [])

            # 목록에서 빠졌어도 프로세스가 살아 있으면 열지 않는다.
            self.sessions = []
            await self.reload(app, pilot)
            self.assertEqual(self.opened, [])

            # 수집이 실패한 때에도 열지 않는다.
            self.alive, self.errors = set(), ["claude: boom"]
            await self.reload(app, pilot)
            self.assertEqual(self.opened, [])

            self.errors = []
            await self.reload(app, pilot)
            self.assertEqual(self.opened, [])  # 옮겨 간 사본이 있는지 한 번 더 본다.
            await self.reload(app, pilot)
            self.assertEqual(self.opened, ["a"])
            await self.reload(app, pilot)
            self.assertEqual(self.opened, ["a"])

            # tmux 에 나타나면 그 세션을 선택한다.
            self.sessions = [
                session("b", Status.WORKING),
                session("a", Status.IDLE, pid=11, pane="%2"),
            ]
            await self.reload(app, pilot)
            self.assertEqual(app.query_one(OptionList).highlighted, 1)
            self.assertEqual(self.right.shown[-1], "a")

    async def test_moving_to_background_needs_no_restart(self):
        app = self.app([session("a", Status.WORKING, pid=10)])
        self.alive = {10}
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("o")
            moved = session("a", Status.WORKING, pid=11)
            moved.background, moved.background_id = True, "ab12"
            self.sessions = [moved]
            await self.reload(app, pilot)
            self.assertEqual((app.pending, self.opened), ({}, []))  # tmux 에 새로 열지 않는다
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(self.right.focused, 1)

    async def test_a_conversation_moved_to_background_under_a_new_id_is_not_reopened(self):
        def fork(name):
            copy = session(name, Status.IDLE, pid=20)
            copy.background, copy.background_id, copy.forked_from = True, name, "a"
            return copy

        for late in (False, True):
            app = self.app([session("a", Status.IDLE, pid=10), fork("earlier")])
            self.alive = {10}
            async with app.run_test(size=(40, 30)) as pilot:
                with self.subTest(late=late):
                    await self.settle(app, pilot)
                    await pilot.press("o")
                    # o 를 누르기 전부터 있던 사본은 옮겨 간 것으로 치지 않는다.
                    await self.reload(app, pilot)
                    self.assertEqual(len(app.pending), 1)

                    self.alive = set()
                    self.sessions = [fork("earlier")]
                    if late:  # 원래 것이 사라진 뒤에 새 사본이 보이는 경우
                        await self.reload(app, pilot)
                    self.sessions = [fork("earlier"), fork("copy")]
                    await self.reload(app, pilot)
                    await self.reload(app, pilot)
                    self.assertEqual((app.pending, self.opened), ({}, []))
                    self.assertEqual(app.selected, fork("copy").key)

    async def test_open_can_be_cancelled(self):
        app = self.app([session("a", Status.IDLE, pid=10)])
        self.alive = {10}
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("o", "o")
            self.sessions, self.alive = [], set()
            await self.reload(app, pilot)
            await self.reload(app, pilot)
            self.assertEqual(self.opened, [])
            self.assertEqual(self.right.shown[-1], None)

    async def test_n_opens_a_new_window_and_moves_to_it(self):
        with tempfile.TemporaryDirectory() as folder:
            old = session("old", Status.IDLE, tool="agy")
            old.cwd = folder
            app = self.app([old])
            self.alive = {50}
            async with app.run_test(size=(36, 30)) as pilot:
                await self.settle(app, pilot)
                await pilot.press("n")
                self.assertIsInstance(app.screen, NewWindow)
                # 선택한 세션의 도구와 폴더가 기본값이다.
                self.assertEqual(app.screen.query_one(Input).value, folder)
                await self.reload(app, pilot)  # 창이 떠 있는 동안의 갱신
                await pilot.press("down", "enter")
                await self.settle(app, pilot)
                self.assertEqual(self.started, [("claude", folder)])
                self.assertEqual((self.right.focused, self.right.shown[-1]), (1, None))
                self.assertEqual(list(app.sessions), ["claude:-:50", old.key])  # 수집 전에도 목록에 있다
                self.assertEqual(app.selected, "claude:-:50")

                # 수집에 잡히면 임시 항목을 바꿔 치우고 선택을 유지한다.
                real = session("real", Status.IDLE, pid=51, pane="%9")
                self.sessions = [old, real]
                await self.reload(app, pilot)
                self.assertEqual(list(app.sessions), [old.key, real.key])
                self.assertEqual((app.selected, self.right.shown[-1]), (real.key, "real"))
                self.assertEqual(app.query_one(OptionList).highlighted, 1)

    async def test_new_window_that_ends_before_being_found_is_removed(self):
        app = self.app([])
        self.alive = {50}
        async with app.run_test(size=(36, 30)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("n")
            self.assertEqual(app.screen.query_one(Input).value, os.getcwd())
            await pilot.press("enter")
            await self.settle(app, pilot)
            self.assertEqual(len(app.sessions), 1)
            self.alive = set()
            await self.reload(app, pilot)
            self.assertEqual(app.sessions, {})

    async def test_folder_field_shows_the_end_of_the_path_and_can_be_typed_over(self):
        old = session("old", Status.IDLE)
        old.cwd = "/" + "long_folder_name/" * 6 + "last"
        app = self.app([old])
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("n")
            await pilot.pause()
            field = app.screen.query_one(Input)
            self.assertGreater(field.scroll_offset.x, 0)  # 경로의 끝이 보인다
            self.assertEqual(field.selected_text, old.cwd)
            await pilot.press("right", "/", "x")
            self.assertEqual(field.value, old.cwd + "/x")

            await pilot.press("escape", "n")
            await pilot.pause()
            field = app.screen.query_one(Input)
            await pilot.press("/", "t", "m", "p")  # 선택된 경로를 바로 덮어쓴다
            self.assertEqual(field.value, "/tmp")

    async def test_new_window_needs_an_existing_folder_and_can_be_cancelled(self):
        app = self.app([])
        async with app.run_test(size=(24, 14)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("n")
            app.screen.query_one(Input).value = "/no/such/folder"
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, NewWindow)
            self.assertIn("폴더가 없습니다", self.messages(app)[-1])
            await pilot.press("escape")
            await pilot.pause()
            self.assertNotIsInstance(app.screen, NewWindow)
            self.assertEqual(self.started, [])

    async def test_f2_renames_the_selected_session(self):
        app = self.app([session("one", Status.WORKING, "옛 이름", pane="%1")])
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("f2")
            await self.settle(app, pilot)
            self.assertEqual(app.screen.query_one(Input).value, "옛 이름")
            await pilot.press(*"new", "enter")  # 전체가 선택돼 있어 바로 치면 바뀐다
            await self.settle(app, pilot)
            self.assertEqual(self.right.renamed, [("one", "new")])
            self.assertEqual(self.right.focused, 0)

            # 그대로 두거나 취소하면 보내지 않는다. 세션 화면에서 눌렀으면 돌아간다.
            await pilot.press("f2", "enter")
            await self.settle(app, pilot)
            self.right.back = True
            await pilot.press("f2", "escape")
            await self.settle(app, pilot)
            self.assertEqual(self.right.renamed, [("one", "new")])
            self.assertEqual(self.right.focused, 1)

    async def test_f2_refuses_sessions_it_must_not_type_into(self):
        app = self.app([
            session("asking", Status.NEEDS_INPUT, pane="%1"),
            session("elsewhere", Status.IDLE),
            session("other", Status.IDLE, pane="%2", tool="codex"),
            session("first", Status.IDLE, pane="%3", tool="agy"),
            session("second", Status.IDLE, pane="%3", tool="agy"),
        ])
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            for _ in range(5):
                await pilot.press("f2")
                await self.settle(app, pilot, 0.05)
                self.assertNotIsInstance(app.screen, ModalScreen)
                await pilot.press("down")
            self.assertEqual(len(self.messages(app)), 5)
            self.assertEqual(self.right.renamed, [])

    async def test_each_tool_has_its_own_color(self):
        for size in ((40, 30), (120, 30)):
            app = self.app([session(t, Status.IDLE, tool=t) for t in ("claude", "agy", "codex")])
            async with app.run_test(size=size) as pilot:
                await self.settle(app, pilot)
                options = app.query_one(OptionList)
                for row, tool in enumerate(("claude", "agy", "codex")):
                    prompt = options.get_option_at_index(row).prompt
                    colored = {prompt.plain[s.start:s.end].strip(): str(s.style) for s in prompt.spans}
                    with self.subTest(size=size, tool=tool):
                        self.assertEqual(colored.get(tool), view.TOOL_COLORS[tool])
        self.assertEqual(len(set(view.TOOL_COLORS.values())), 3)


if __name__ == "__main__":
    unittest.main()
