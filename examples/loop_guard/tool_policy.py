"""PreToolUse policy for unattended PM -> DEV -> QA agent loops.

A coding agent that runs at night with nobody watching gets three roles, and every tool call
passes through `decide()` before it runs (Claude Code calls it as a PreToolUse hook):

- PM (planner) may only read.
- DEV may read and write inside its own git worktree and run shell commands.
- QA may read everything in the worktree but write only into a scratch folder for its report.

Rules that apply to everyone:
- No sub-agents, web access, MCP tools or schedulers inside a loop.
- Reads and writes are confined to allowed roots; symlinks are resolved before the check.
- Secrets are refused by file name even inside allowed roots.
- Shell commands are screened by a deny list, then rewritten to run inside a bubblewrap jail:
  no network, read-only system, an empty HOME and /tmp, write access only to the worktree.
- Git is read-only for the agent. Commit, reset and branches belong to the harness, push to nobody.

A deny list is not a sandbox. The jail is the real boundary; the list gives the agent a clear
reason early, so it does not waste a round fighting the sandbox.
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field

BLOCKED_TOOLS = {"Agent", "Task", "WebFetch", "WebSearch", "Skill", "NotebookEdit", "CronCreate"}
GIT_READ_ONLY = {"status", "diff", "log", "show", "ls-files", "grep", "blame", "rev-parse"}
BASH_DENY = [
    (r"(^|[\s;&|(`])sudo\b", "sudo is not allowed"),
    (r"\bsystemctl\b|\bpm2\b|\bdocker\b", "services are off limits"),
    (r"\bcrontab\b|\bat\s+-", "schedulers are off limits"),
    (r"\bssh\b|\bscp\b|\brsync\b|\bnc\b|\bcurl\b|\bwget\b", "no remote connections"),
    (r"\bclaude\b", "no nested agent"),
    (r"\bbwrap\b|\bunshare\b|\bchroot\b|\bmount\b", "do not touch the isolation"),
    (r"(^|[\s;&|(`])(reboot|shutdown|poweroff)\b", "no power control"),
    (r"\b(pip|npm|apt|apt-get)\s+(install|add|i)\b", "no package installs"),
]
# Matches the last path component only ([^/]*), so a folder named "secrets-test" does not hide its whole tree.
SENSITIVE = re.compile(r"(^|/)(\.env(\.[^/]*)?|id_[a-z0-9]+|[^/]*\.pem|[^/]*\.key|credentials[^/]*|cookies[^/]*|[^/]*secret[^/]*)$",
                       re.I)
GIT_SUB = re.compile(r"\bgit\b(?:\s+-[-\w=./]+(?:\s+[\w./~-]+)?)*\s+([a-z][\w-]*)")


@dataclass
class LoopConfig:
    role: str                      # "pm" | "dev" | "qa"
    worktree: str                  # the only writable place
    read_roots: list[str] = field(default_factory=list)  # extra read-only places (docs, design rules)


def inside(path: str, root: str) -> bool:
    p, r = os.path.realpath(path), os.path.realpath(root)
    return p == r or p.startswith(r.rstrip("/") + "/")


def jail(cfg: LoopConfig, command: str) -> list[str]:
    """Wrap a shell command in bubblewrap. Nothing written by the agent runs outside this."""
    wt = cfg.worktree
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session",
            "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc"]
    for p in ("/bin", "/lib", "/lib64", "/sbin"):
        if os.path.islink(p):
            args += ["--symlink", os.readlink(p), p]
        elif os.path.isdir(p):
            args += ["--ro-bind", p, p]
    home = os.path.expanduser("~")
    args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", home]
    for p in cfg.read_roots:
        args += ["--ro-bind-try", p, p]
    args += ["--bind", wt, wt, "--chdir", wt, "--",
             "env", "-i", f"HOME={home}", "PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8",
             "bash", "-c", command]
    return args


def _deny(why: str) -> dict:
    return {"permissionDecision": "deny", "permissionDecisionReason": f"loop harness: {why}"}


def _allow(updated: dict | None = None) -> dict:
    out = {"permissionDecision": "allow"}
    if updated is not None:
        out["updatedInput"] = updated
    return out


def decide(cfg: LoopConfig, event: dict) -> dict | None:
    """Return a hook decision, or None to fall back to normal permissions (which deny in headless mode)."""
    tool = event.get("tool_name", "")
    ti = event.get("tool_input") or {}
    wt = cfg.worktree

    if tool in BLOCKED_TOOLS or tool.startswith("mcp__"):
        return _deny(f"tool {tool} is blocked inside a loop")

    if tool in ("Read", "Glob", "Grep"):
        path = ti.get("file_path") or ti.get("path") or wt
        if not os.path.isabs(path):
            path = os.path.join(wt, path)
        pattern = ti.get("pattern", "") if tool == "Glob" else ""
        if pattern.startswith("/") or ".." in pattern.split("/"):
            return _deny("glob pattern must be relative, without ..")
        if SENSITIVE.search(os.path.realpath(path)):
            return _deny("sensitive file")
        if not any(inside(path, r) for r in [wt, *cfg.read_roots]):
            return _deny("reads are limited to the worktree and the listed read roots")
        return _allow()

    if tool in ("Edit", "Write", "MultiEdit"):
        path = ti.get("file_path", "")
        if not os.path.isabs(path):
            path = os.path.join(wt, path)
        root = os.path.join(wt, ".loop", "qa") if cfg.role == "qa" else wt
        if cfg.role == "pm" or not inside(path, root):
            return _deny(f"writes are limited to {root}" if cfg.role != "pm" else "the planner does not write")
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(wt))
        first = rel.split(os.sep)[0]
        if first in (".git", ".claude") or (cfg.role != "qa" and first == ".loop"):
            return _deny(f"{rel} is protected")
        return _allow()

    if tool == "Bash":
        if cfg.role == "pm":
            return _deny("the planner does not run commands")
        cmd = ti.get("command", "")
        for pattern, why in BASH_DENY:
            if re.search(pattern, cmd):
                return _deny(why)
        for sub in GIT_SUB.findall(cmd):
            if sub not in GIT_READ_ONLY:
                return _deny(f"git {sub} is reserved for the harness")
        return _allow({**ti, "command": shlex.join(jail(cfg, cmd))})

    return None
