import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from uca import prompt

RULE = "─" * 40
GREY_RULE = f"\x1b[38;5;244m{RULE}"


def screen(*lines):
    return "\n".join(lines)


class EmptyInputTest(unittest.TestCase):
    # 화면은 실제 claude 2.1 과 agy 1.6 을 capture-pane -e 로 본 모양이다.
    def check(self, line, column=2, marker="❯", above=GREY_RULE, below=GREY_RULE):
        return prompt.is_empty(screen("답변", above, line, below, "  footer"), (column, 2), marker)

    def test_empty_input_with_ghost_text(self):
        self.assertTrue(self.check('\x1b[39m❯\xa0\x1b[2mTry "write a test"\x1b[0m'))
        self.assertTrue(self.check("\x1b[38;5;248m❯\xa0\x1b[39m"))  # 작업 중
        self.assertTrue(self.check("\x1b[94m>\x1b[39m \x1b[90mAuto mode: shift+tab\x1b[39m", marker=">"))

    def test_a_draft_is_not_empty_even_with_the_cursor_at_its_start(self):
        self.assertFalse(self.check("\x1b[39m❯\xa0abc", column=5))
        self.assertFalse(self.check("\x1b[39m❯\xa0abc"))
        self.assertFalse(self.check("\x1b[94m>\x1b[39m abc", marker=">"))
        self.assertFalse(self.check("\x1b[39m❯\xa0\x1b[38;2;200;90;2mabc"))  # 색의 값 2 는 흐림이 아니다

    def test_dialogs_and_multiline_drafts_are_not_the_input(self):
        self.assertFalse(self.check(" ❯ 1. Yes", above=" Do you want to proceed?", below="   2. No"))
        self.assertFalse(self.check("❯ 1. Yes"))
        self.assertFalse(self.check("❯\xa0", below="  둘째 줄"))
        self.assertFalse(self.check("❯\xa0", above="❯\xa0첫 줄"))
        self.assertFalse(prompt.is_empty("", (2, 5), "❯"))


FAKE_INPUT = """
import sys, time
rule = "─" * 40
sys.stdout.write(f"\\x1b[2J\\x1b[H{rule}\\n❯ {sys.argv[2]}\\n{rule}\\x1b[2;{3 + len(sys.argv[2])}H")
sys.stdout.flush()
line = sys.stdin.readline()
open(sys.argv[1], "w", encoding="utf-8").write(line)
time.sleep(30)
"""


@unittest.skipUnless(shutil.which("tmux"), "tmux 필요")
class RenameInTmuxTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.socket = f"uca-test-{os.getpid()}-{self.id().rsplit('.', 1)[-1]}"
        self.addCleanup(
            subprocess.run, ["tmux", "-L", self.socket, "kill-server"], capture_output=True
        )

    def start(self, draft=""):
        out = self.folder / "typed"
        pane = subprocess.run(
            ["tmux", "-u", "-L", self.socket, "-f", "/dev/null", "new-session", "-d", "-x", "80", "-y", "20",
             "-P", "-F", "#{pane_id}", sys.executable, "-X", "utf8", "-c", FAKE_INPUT, str(out), draft],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        return pane, out

    def typed(self, out):
        for _ in range(100):
            if out.exists() and out.read_text(encoding="utf-8"):
                return out.read_text(encoding="utf-8")
            time.sleep(0.05)
        return ""

    def test_types_the_command_and_presses_enter(self):
        pane, out = self.start()
        prompt.rename(self.socket, pane, "claude", "새 이름 $HOME 끝;", wait=5)
        self.assertEqual(self.typed(out), "/rename 새 이름 $HOME 끝;\n")

    def test_sends_nothing_when_something_is_already_typed(self):
        pane, out = self.start("쓰던 글")
        with self.assertRaises(RuntimeError):
            prompt.rename(self.socket, pane, "claude", "새 이름", wait=1)
        self.assertFalse(out.exists())

    def test_sends_nothing_when_the_pane_shows_something_else(self):
        pane, out = self.start()
        with self.assertRaises(RuntimeError):
            prompt.rename(self.socket, pane, "claude", "새 이름", wait=1, ready=lambda: False)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
