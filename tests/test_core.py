import io
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

from uca import frame, view, viewer
from uca.core import Message, Session, Status, agy, claude, codex, tmux
from uca.core.collect import collect
from uca.core.model import TmuxPane, clean

A = "aaaaaaaa-0000-0000-0000-000000000001"
B = "bbbbbbbb-0000-0000-0000-000000000002"
C = "cccccccc-0000-0000-0000-000000000003"
NEW = "dddddddd-0000-0000-0000-000000000004"


def fake_process(proc, pid, comm, args, cwd="/work/demo", ppid=1, files=()):
    base = proc / str(pid)
    (base / "fd").mkdir(parents=True)
    (base / "comm").write_text(comm + "\n")
    (base / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")
    (base / "stat").write_text(f"{pid} (a b) c) S {ppid} 0 0")
    os.symlink(cwd, base / "cwd")
    for i, target in enumerate(files):
        os.symlink(target, base / "fd" / str(i))


def write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


class TempDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.proc = Path(tmp.name) / "proc"
        self.home.mkdir()
        self.proc.mkdir()


class ClaudeTest(TempDir):
    def test_status_mapping(self):
        entries = [
            {"status": "busy"},
            {"status": "shell"},
            {"status": "idle"},
            {"status": "waiting", "waitingFor": "permission prompt"},
            {"kind": "background", "state": "blocked", "id": "x1"},
            {"kind": "background", "state": "done"},
            {"kind": "background", "status": "idle", "state": "blocked"},
            {"status": "something-new"},
        ]
        got = [s.status for s in claude.parse(entries, self.home)]
        self.assertEqual(
            got,
            [Status.WORKING, Status.IDLE, Status.IDLE, Status.NEEDS_INPUT,
             Status.NEEDS_INPUT, Status.IDLE, Status.IDLE, Status.UNKNOWN],
        )
        self.assertEqual(claude.parse(entries, self.home)[3].detail, "permission prompt")

    def test_busy_with_only_a_shell_left_is_idle(self):
        write_json = lambda path, data: (path.parent.mkdir(parents=True, exist_ok=True), path.write_text(json.dumps(data)))
        write_json(self.home / ".claude/sessions/10.json", {"sessionId": A, "status": "shell"})
        write_json(self.home / ".claude/sessions/11.json", {"sessionId": B, "status": "busy"})
        write_json(self.home / ".claude/sessions/12.json", {"sessionId": "stale", "status": "shell"})
        entries = [
            {"pid": pid, "sessionId": sid, "status": "busy", "state": "blocked", "kind": "background"}
            for pid, sid in ((10, A), (11, B), (12, C), (13, NEW))
        ]
        got = [s.status for s in claude.parse(entries, self.home)]
        self.assertEqual(got, [Status.IDLE, Status.WORKING, Status.WORKING, Status.WORKING])

    def test_reads_which_conversation_a_background_session_was_forked_from(self):
        roster = self.home / ".claude/daemon/roster.json"
        roster.parent.mkdir(parents=True)
        launch = lambda **kw: {"dispatch": {"launch": kw}}
        roster.write_text(json.dumps({"workers": {
            "b1": launch(mode="resume", fork=True, sessionId=f"/x/projects/p/{A}.jsonl"),
            "c1": launch(mode="resume", fork=True, sessionId=B),
            "d1": launch(mode="resume", fork=False, sessionId=C),
            "e1": launch(mode="prompt"),
        }}))
        entries = [{"id": i} for i in ("b1", "c1", "d1", "e1", "f1")] + [{}]
        got = [s.forked_from for s in claude.parse(entries, self.home)]
        self.assertEqual(got, [A, B, None, None, None, None])

    def test_history_skips_internal_records_and_reads_past_a_huge_line(self):
        write_jsonl(
            self.home / ".claude/projects/p" / f"{A}.jsonl",
            [
                {"type": "user", "message": {"content": "요청입니다"}},
                {"type": "user", "message": {"content": "<command-name>/x</command-name>"}},
                {"type": "user", "isMeta": True, "message": {"content": "meta"}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "content": "출력"}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "응답"}]}},
                {"type": "assistant", "isSidechain": True,
                 "message": {"content": [{"type": "text", "text": "subagent 말"}]}},
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "name": "Bash", "input": {"command": "git status"}}]}},
                {"type": "api-request-blob", "blob": "x" * 700_000},
            ],
        )
        got = [(m.role, m.text) for m in claude.history(A, home=self.home)]
        self.assertEqual(got, [("user", "요청입니다"), ("assistant", "응답"), ("tool", "Bash git status")])
        self.assertEqual([m.text for m in claude.history(A, limit=2, home=self.home)], ["응답", "Bash git status"])

    def test_transcript_path_rejects_glob_characters(self):
        self.assertIsNone(claude.transcript_path("*", self.home))


class AgyTest(TempDir):
    def lock(self, conversation):
        return f"{self.home}/.gemini/antigravity-cli/presence/{conversation}.lock"

    def make_db(self, rows):
        path = agy.data_dir(self.home) / "conversation_summaries.db"
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        db.execute(
            "create table conversation_summaries (conversation_id text, title text, preview text,"
            " status text, not_fully_idle numeric, has_waiting_steps numeric,"
            " non_top_level numeric, last_modified_time datetime)"
        )
        for conversation, status, busy, waiting, child in rows:
            db.execute(
                "insert into conversation_summaries values (?,?,?,?,?,?,?,?)",
                (conversation, "제목", "", "CASCADE_RUN_STATUS_" + status, busy, waiting, child,
                 "2026-12-28 15:50:18.646898662+00:00"),
            )
        db.commit()
        db.close()

    def test_pairs_processes_with_conversations(self):
        self.make_db([(A, "IDLE", 0, 0, 0), (B, "RUNNING", 1, 1, 0), (C, "RUNNING", 1, 0, 1)])
        fake_process(self.proc, 10, "agy", ["agy"], files=[self.lock(A)])
        fake_process(self.proc, 11, "agy", ["agy"], files=[self.lock(B), self.lock(C)])
        fake_process(self.proc, 12, "agy", ["agy", "server", "status"])
        fake_process(self.proc, 13, "agy", ["agy"])
        fake_process(self.proc, 14, "agy", ["agy"], files=[self.lock(NEW)])
        fake_process(self.proc, 15, "bash", ["bash"])
        got = {s.pid: s for s in agy.collect(self.home, self.proc)}
        self.assertEqual(sorted(got), [10, 11, 13, 14])
        self.assertEqual(got[10].status, Status.IDLE)
        self.assertEqual(got[11].status, Status.NEEDS_INPUT)
        self.assertEqual(got[11].session_id, B)  # subagent 대화 C 는 빠진다
        self.assertEqual(got[13].status, Status.UNKNOWN)
        self.assertEqual(got[14].status, Status.UNKNOWN)
        self.assertIsNotNone(got[10].last_activity)

    def test_history_unwraps_user_request(self):
        write_jsonl(
            agy.transcript_path(A, self.home),
            [
                {"type": "USER_INPUT", "content": "<USER_REQUEST>\n해줘\n</USER_REQUEST>\n<ADDITIONAL_METADATA>x</ADDITIONAL_METADATA>"},
                {"type": "PLANNER_RESPONSE", "content": "했습니다",
                 "tool_calls": [{"name": "run_command", "args": {"toolSummary": '"상태 확인"'}}]},
            ],
        )
        got = [(m.role, m.text) for m in agy.history(A, home=self.home)]
        self.assertEqual(got, [("user", "해줘"), ("assistant", "했습니다"), ("tool", "run_command 상태 확인")])


class CodexTest(TempDir):
    def test_lists_sessions_but_not_helpers(self):
        fake_process(self.proc, 20, "codex", ["codex"])
        fake_process(self.proc, 21, "codex", ["codex", "app-server"])
        self.assertEqual([s.pid for s in codex.collect(self.proc)], [20])


class TmuxTest(TempDir):
    def test_parse_keeps_separator_in_session_name(self):
        (pane,) = tmux.parse_panes("%3|100|1|0|주식|리포트\n")
        self.assertEqual((pane.session, pane.label), ("주식|리포트", "주식|리포트:1.0"))

    def test_queries_ignore_the_tmux_server_we_are_running_inside(self):
        # 목록 화면은 화면 틀 서버 안에서 돈다. $TMUX 가 남으면 그 서버를 조회하게 된다.
        done = subprocess.CompletedProcess([], 0, stdout="%1|100|0|0|mine\n", stderr="")
        inside = {"TMUX": "/tmp/frame,1,0", "TMUX_PANE": "%1"}
        with mock.patch.dict(os.environ, inside), mock.patch.object(tmux.subprocess, "run", return_value=done) as run:
            self.assertEqual([p.session for p in tmux.list_panes()], ["mine"])
        env = run.call_args.kwargs["env"]
        self.assertNotIn("TMUX", env)
        self.assertNotIn("TMUX_PANE", env)

    def test_find_pane_walks_parents(self):
        fake_process(self.proc, 100, "bash", ["bash"])
        fake_process(self.proc, 200, "claude", ["claude"], ppid=100)
        pane = TmuxPane("%1", 100, "s", 0, 0)
        self.assertEqual(tmux.find_pane(200, [pane], self.proc), pane)
        self.assertIsNone(tmux.find_pane(999, [pane], self.proc))

    def test_temporary_view_session_is_not_reported_as_location(self):
        fake_process(self.proc, 100, "bash", ["bash"])
        real = TmuxPane("%1", 100, "work", 0, 0)
        temp = TmuxPane("%1", 100, tmux.VIEW_PREFIX + "_1_1", 0, 0)
        for panes in ([real, temp], [temp, real]):
            self.assertEqual(tmux.find_pane(100, panes, self.proc), real)


class FrameTest(unittest.TestCase):
    def test_right_side_attaches_tmux_sessions_and_reads_others(self):
        outside = Session("claude", A, 1, "/w", "-대시; rm -rf ~", Status.IDLE)
        command = frame.right_command(outside, None, "v1")
        self.assertIn(f"--view claude {A}", command)
        self.assertIn("'--title=-대시; rm -rf ~'", command)
        background = Session("claude", A, 1, "/w", "t", Status.IDLE, background=True, background_id="ab12")
        self.assertTrue(frame.right_command(background, None, "v1").startswith("claude attach ab12;"))
        inside = Session("claude", A, 1, "/w", "t", Status.IDLE, tmux=TmuxPane("%7", 1, "my work", 2, 0))
        command = frame.right_command(inside, "other", "v1")
        self.assertIn("tmux -u -L other new-session -t '=my work' -s v1", command)
        self.assertIn("select-window -t :2", command)
        markdown = frame.right_command(inside, "other", "v1", markdown=True)
        self.assertIn(f"--view claude {A}", markdown)
        self.assertIn("--live", markdown)
        codex_session = Session("codex", None, 1, "/w", "t", Status.UNKNOWN, tmux=inside.tmux)
        self.assertIn("new-session", frame.right_command(codex_session, None, "v1", markdown=True))


@unittest.skipUnless(shutil.which("tmux"), "tmux 필요")
class LayoutTest(unittest.TestCase):
    def setUp(self):
        # 테스트마다 다른 서버를 쓴다. 같은 이름이면 종료 중인 서버에 접속할 수 있다.
        self.SOCKET = f"uca-layout-test-{os.getpid()}-{self._testMethodName}"

    def tearDown(self):
        subprocess.run(["tmux", "-L", self.SOCKET, "kill-server"], capture_output=True)

    def geometry(self):
        out = frame.ui(self.SOCKET, "list-panes", "-t", "t", "-F", "#{pane_id} #{pane_left} #{pane_top} #{pane_width} #{pane_height}")
        return {line.split()[0]: tuple(map(int, line.split()[1:])) for line in out.splitlines()}

    def active(self):
        return frame.ui(self.SOCKET, "display-message", "-p", "-t", "t", "#{pane_id}")

    def test_shift_tab_switches_panes_and_tab_is_left_to_the_session(self):
        frame.ui(self.SOCKET, "new-session", "-d", "-s", "t", "sleep 30")
        for option in frame.OPTIONS:
            frame.ui(self.SOCKET, *option)
        lines = frame.ui(self.SOCKET, "list-keys", "-T", "root").splitlines()
        keys = {parts[3]: " ".join(parts[4:]) for parts in map(str.split, lines)}
        self.assertEqual(keys["BTab"], "select-pane -t :.+")
        self.assertEqual(keys["M-i"], "send-keys BTab")
        self.assertNotIn("Tab", keys)

    def test_f2_goes_to_the_list_and_remembers_to_come_back(self):
        right = frame.ui(self.SOCKET, "new-session", "-d", "-s", "t", "-P", "-F", "#{pane_id}", "sleep 30")
        left = frame.ui(self.SOCKET, "split-window", "-h", "-b", "-t", right, "-P", "-F", "#{pane_id}", "sleep 30")
        binding = frame.rename_binding(left)
        frame.ui(self.SOCKET, *binding)
        pane = frame.RightPane(self.SOCKET, right)
        for focused, back in ((right, True), (left, False)):
            frame.ui(self.SOCKET, "select-pane", "-t", focused)
            frame.ui(self.SOCKET, *binding[3:])
            self.assertEqual(self.active(), left)
            self.assertEqual(pane.take_back(), back)
            self.assertFalse(pane.take_back())

    def test_alt_arrow_bindings_move_the_list(self):
        right = frame.ui(self.SOCKET, "new-session", "-d", "-s", "t", "-x", "140", "-y", "40", "-P", "-F", "#{pane_id}", "sleep 30")
        left = frame.ui(self.SOCKET, "split-window", "-h", "-b", "-l", "44", "-t", right, "-P", "-F", "#{pane_id}", "sleep 30")
        bindings = {b[2]: b for b in frame.layout_bindings(left, right)}
        for binding in bindings.values():
            frame.ui(self.SOCKET, *binding)
        self.assertEqual(frame.ui(self.SOCKET, "list-keys", "-T", "root").count("set-hook"), 4 * 2)

        for focused in (left, right):
            frame.ui(self.SOCKET, "select-pane", "-t", focused)
            # 직전 배치와 상관없이 같은 결과가 나오는지 순서를 섞어 누른다.
            for key in ("M-Up", "M-Down", "M-Right", "M-Up", "M-Left", "M-Down", "M-Left"):
                with self.subTest(focused=focused, key=key):
                    # 바인딩에 넣은 명령을 그대로 실행한다.
                    frame.ui(self.SOCKET, *bindings[key][3:])
                    got = self.geometry()
                    x, y, width, height = got[left]
                    if key in ("M-Left", "M-Right"):
                        self.assertEqual((y, width, height), (0, 42, 40))  # 140 칸의 30%
                        self.assertEqual(x == 0, key == "M-Left")
                    else:
                        self.assertEqual((x, width, height), (0, 140, 16))
                        self.assertEqual(y == 0, key == "M-Up")
                    self.assertEqual(self.active(), focused)

        # 마지막 배치는 좌우. 창 크기가 바뀌어도 3 : 7 이 유지된다.
        frame.ui(self.SOCKET, "resize-window", "-t", "t", "-x", "200", "-y", "40")
        time.sleep(0.3)
        self.assertEqual(self.geometry()[left][2], 60)


@unittest.skipUnless(shutil.which("tmux"), "tmux 필요")
class OpenInTmuxTest(unittest.TestCase):
    def setUp(self):
        # 테스트마다 다른 서버를 쓴다. 같은 이름이면 종료 중인 서버에 접속할 수 있다.
        self.SOCKET = f"uca-test-{os.getpid()}-{self._testMethodName}"

    def tearDown(self):
        subprocess.run(["tmux", "-L", self.SOCKET, "kill-server"], capture_output=True)

    def test_opens_in_project_folder_with_unique_name(self):
        with tempfile.TemporaryDirectory(suffix=".v2") as folder:
            session = Session("claude", A, 1, folder, "t", Status.IDLE)
            with mock.patch.object(view, "agent_command", return_value=["sleep", "30"]):
                first = frame.open_in_tmux(session, self.SOCKET)
                second = frame.open_in_tmux(session, self.SOCKET)
            self.assertEqual(second, f"{first}-2")
            self.assertNotIn(".", first)
            time.sleep(0.3)
            self.assertEqual({p.session for p in tmux.list_panes(self.SOCKET)}, {first, second})

    def test_starts_a_new_tool_and_reports_its_pane(self):
        with tempfile.TemporaryDirectory(suffix=".v2") as folder:
            with mock.patch.object(frame, "agents", return_value={"agy": "cat"}):
                first = frame.start_in_tmux("agy", folder, self.SOCKET)
                second = frame.start_in_tmux("agy", folder, self.SOCKET)
            self.assertEqual(second.tmux.session, f"{first.tmux.session}-2")
            self.assertNotEqual(first.key, second.key)
            panes = {p.pane_id: p for p in tmux.list_panes(self.SOCKET)}
            self.assertEqual(panes[first.tmux.pane_id], first.tmux)
            self.assertEqual(first.pid, first.tmux.pane_pid)
            where = frame.ui(self.SOCKET, "display-message", "-p", "-t", first.tmux.pane_id, "#{pane_current_path}")
            self.assertEqual(where, os.path.realpath(folder))


class CollectTest(unittest.TestCase):
    def test_one_failing_source_does_not_hide_the_others(self):
        def broken():
            raise RuntimeError("boom")

        def working():
            return [
                Session("agy", "old", 1, "/a", "t", Status.IDLE, last_activity=1),
                Session("agy", "new", 2, "/a", "t", Status.IDLE, last_activity=2),
                Session("agy", "ask", 3, "/a", "t", Status.NEEDS_INPUT),
            ]

        got = collect("uca-test-no-such-server", {"claude": broken, "agy": working})
        self.assertEqual([s.session_id for s in got.sessions], ["ask", "new", "old"])
        self.assertEqual(got.errors, ["claude: boom"])


class BackgroundTest(unittest.TestCase):
    def test_background_sessions_are_not_mapped_to_a_pane(self):
        source = lambda: [Session("claude", A, os.getpid(), "/w", "t", Status.IDLE, background=True)]
        with mock.patch.object(tmux, "list_panes", return_value=[TmuxPane("%1", os.getpid(), "s", 0, 0)]):
            got = collect(sources={"claude": source})
        self.assertIsNone(got.sessions[0].tmux)


class ViewerTest(unittest.TestCase):
    def test_renders_markdown_without_losing_text(self):
        console = Console(width=70, color_system=None, record=True, file=io.StringIO())
        reply = "# 큰 제목\n\n**굵게** kill <PID> now\n\n| 이름 | 값 |\n|---|---|\n| a | 1 |\n\n```sh\nls -l\n```"
        viewer.render(console, "t", "/w", "claude", [
            Message("user", "첫 줄\n둘째 줄"),
            Message("assistant", reply),
            Message("tool", "Bash one"),
            Message("tool", "Bash two"),
        ])
        out = console.export_text()
        for expected in ("큰 제목", "굵게 kill <PID> now", "ls -l", "⏺ Bash one\n  ⏺ Bash two"):
            self.assertIn(expected, "\n".join(line.rstrip() for line in out.splitlines()))
        for marker in ("# 큰", "**", "|---|", "```"):
            self.assertNotIn(marker, out)
        self.assertNotIn("첫 줄 둘째 줄", out)


class ViewTest(unittest.TestCase):
    def test_age(self):
        self.assertEqual(view.age(100, 130), "30초 전")
        self.assertEqual(view.age(100, 100 + 7200), "2시간 전")
        self.assertEqual(view.age(None), "-")

    def test_agent_command(self):
        session = Session("claude", A, 1, "/work/my app.v2", "t", Status.IDLE)
        self.assertEqual(view.agent_command(session), ["claude", "--resume", A])
        self.assertEqual(view.tmux_name(session), "my_app_v2")
        session.background, session.background_id = True, "ab12"
        self.assertEqual(view.agent_command(session), ["claude", "attach", "ab12"])
        self.assertIsNone(view.agent_command(Session("codex", None, 1, "/w", "t", Status.UNKNOWN)))

    def test_clean_removes_terminal_escapes(self):
        self.assertEqual(clean("a\x1b]0;x\x07b\n"), "a]0;xb\n")


if __name__ == "__main__":
    unittest.main()
