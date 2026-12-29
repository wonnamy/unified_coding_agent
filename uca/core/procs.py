"""Linux /proc 읽기."""

from __future__ import annotations

import os
from pathlib import Path

PROC = Path("/proc")


def pids(proc: Path = PROC) -> list[int]:
    return sorted(int(p.name) for p in proc.iterdir() if p.name.isdigit())


def comm(pid: int, proc: Path = PROC) -> str:
    try:
        return (proc / str(pid) / "comm").read_text(errors="replace").strip()
    except OSError:
        return ""


def cmdline(pid: int, proc: Path = PROC) -> list[str]:
    try:
        raw = (proc / str(pid) / "cmdline").read_bytes()
    except OSError:
        return []
    return [a.decode(errors="replace") for a in raw.split(b"\0") if a]


def cwd(pid: int, proc: Path = PROC) -> str:
    try:
        return os.readlink(proc / str(pid) / "cwd")
    except OSError:
        return ""


def parent(pid: int, proc: Path = PROC) -> int:
    try:
        stat = (proc / str(pid) / "stat").read_text(errors="replace")
        # "pid (comm) state ppid ..." 이고 comm 에는 공백과 괄호가 들어갈 수 있다.
        return int(stat[stat.rindex(")") + 1 :].split()[1])
    except (OSError, ValueError, IndexError):
        return 0


def open_files(pid: int, proc: Path = PROC) -> list[str]:
    out = []
    try:
        for fd in (proc / str(pid) / "fd").iterdir():
            try:
                out.append(os.readlink(fd))
            except OSError:
                continue
    except OSError:
        pass
    return out
