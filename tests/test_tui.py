import unittest

from textual.widgets import OptionList

from uca.core import Session, Snapshot, Status
from uca.core.model import TmuxPane
from uca.tui import SessionList


def session(name, status, title="제목", pid=None, pane=None, tool="claude"):
    tmux = TmuxPane(pane, 1, "work", 0, 0) if pane else None
    return Session(tool, name, pid, f"/work/{name}", title, status, tmux=tmux)


class FakeRight:
    def __init__(self):
        self.shown, self.focused, self.markdown = [], 0, []

    def show(self, session, markdown=False):
        self.shown.append(session.session_id if session else None)
        self.markdown.append(markdown)

    def focus(self):
        self.focused += 1


class SessionListTest(unittest.IsolatedAsyncioTestCase):
    def app(self, sessions):
        self.sessions, self.errors = sessions, []
        self.right, self.opened, self.alive = FakeRight(), [], set()
        return SessionList(
            lambda: Snapshot(list(self.sessions), list(self.errors)),
            self.right,
            lambda s: self.opened.append(s.session_id) or "work",
            interval=3600,
            alive_fn=lambda pid: pid in self.alive,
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

    async def test_open_can_be_cancelled(self):
        app = self.app([session("a", Status.IDLE, pid=10)])
        self.alive = {10}
        async with app.run_test(size=(40, 30)) as pilot:
            await self.settle(app, pilot)
            await pilot.press("o", "o")
            self.sessions, self.alive = [], set()
            await self.reload(app, pilot)
            self.assertEqual(self.opened, [])
            self.assertEqual(self.right.shown[-1], None)


if __name__ == "__main__":
    unittest.main()
