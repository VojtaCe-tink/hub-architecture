"""Tests for the three examples. No network, no real commands, no shared state.

Run: python -m pytest -q
"""
import shlex
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("examples/approval_gate", "examples/watcher", "examples/loop_guard"):
    sys.path.insert(0, str(ROOT / sub))

import alert_state as w  # noqa: E402
import confirm_action as ca  # noqa: E402
import tool_policy as tp  # noqa: E402


# ---------------------------------------------------------------- approval gate

class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="done\n", stderr="")


def test_gate_runs_once_on_yes():
    run = FakeRunner()
    gate = ca.Gate("Deploy", ["deploy.sh", "--prod"], run)
    assert gate.decide("a=yes") == ("EXECUTED rc=0", "done\n")
    assert gate.decide("a=yes")[0] == "GONE"
    assert run.calls == [["deploy.sh", "--prod"]]


@pytest.mark.parametrize("body", ["a=no", "", "a=YES", "a=yes&cmd=rm", "a=yes "])
def test_gate_anything_but_exact_yes_cancels(body):
    run = FakeRunner()
    gate = ca.Gate("Deploy", ["deploy.sh"], run)
    assert gate.decide(body)[0] == "CANCELLED"
    assert run.calls == []


def test_gate_parallel_clicks_run_once():
    run = FakeRunner()
    gate = ca.Gate("Deploy", ["deploy.sh"], run)
    threads = [threading.Thread(target=gate.decide, args=("a=yes",)) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(run.calls) == 1


def test_gate_http_wrong_token_is_404_and_right_token_runs():
    run = FakeRunner()
    gate = ca.Gate("<script>x</script>", ["deploy.sh"], run)
    from http.server import ThreadingHTTPServer
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ca.make_handler(gate))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/wrong-token", timeout=5)
        assert e.value.code == 404
        page = urllib.request.urlopen(f"{base}/{gate.token}", timeout=5).read().decode()
        assert "deploy.sh" in page and "<script>x" not in page and run.calls == []
        urllib.request.urlopen(f"{base}/{gate.token}", data=b"a=yes", timeout=5).read()
        assert run.calls == [["deploy.sh"]]
        with pytest.raises(urllib.error.HTTPError):  # page is gone after use
            urllib.request.urlopen(f"{base}/{gate.token}", timeout=5)
    finally:
        srv.shutdown()


# ---------------------------------------------------------------- watcher

def bad(label="Backup"):
    return w.CheckResult(False, label, "last run 30 h ago")


def good(label="Backup"):
    return w.CheckResult(True, label)


def test_health_needs_two_failures_then_alerts_once():
    s, msgs, _ = w.update_health({}, {"backup": bad()})
    assert msgs == []
    s, msgs, flipped = w.update_health(s, {"backup": bad()})
    assert len(msgs) == 1 and "10 min" in msgs[0] and flipped == ["backup"]
    s, msgs, _ = w.update_health(s, {"backup": bad()})
    assert msgs == []


def test_health_reports_recovery_once():
    s = {"backup": {"ok": False, "fails": 3, "alerted": True}}
    s, msgs, _ = w.update_health(s, {"backup": good()})
    assert msgs == ["Backup: back to normal."]
    s, msgs, _ = w.update_health(s, {"backup": good()})
    assert msgs == []


def test_health_flap_without_alert_is_silent():
    s, msgs, _ = w.update_health({}, {"backup": bad()})
    s, msgs2, _ = w.update_health(s, {"backup": good()})
    assert msgs == msgs2 == []


def test_health_undelivered_message_is_retried():
    s, _, _ = w.update_health({}, {"backup": bad()})
    s, msgs, flipped = w.update_health(s, {"backup": bad()})
    assert msgs
    s = w.rollback(s, flipped)  # send failed
    s, msgs, _ = w.update_health(s, {"backup": bad()})
    assert len(msgs) == 1


def test_health_drops_removed_checks_and_does_not_mutate_input():
    old = {"gone": {"ok": True, "fails": 0, "alerted": False}}
    new, _, _ = w.update_health(old, {"backup": good()})
    assert "gone" not in new and "gone" in old


def test_events_reported_once_and_field_order_irrelevant():
    items = [{"course": "Control", "points": 8}, {"points": 8, "course": "Control"}]
    fresh, seen = w.new_events(items, {}, ["course", "points"], now=1000)
    assert len(fresh) == 1
    fresh, seen = w.new_events(items, seen, ["course", "points"], now=2000)
    assert fresh == []


def test_events_changed_value_is_new_and_old_entries_expire():
    _, seen = w.new_events([{"course": "Control", "points": 8}], {}, ["course", "points"], now=0)
    fresh, seen = w.new_events([{"course": "Control", "points": 9}], seen, ["course", "points"], now=10)
    assert len(fresh) == 1
    _, seen = w.new_events([], seen, ["course", "points"], now=61 * 86400)
    assert seen == {}


# ---------------------------------------------------------------- loop guard

@pytest.fixture
def cfg(tmp_path):
    wt = tmp_path / "wt"
    (wt / "src").mkdir(parents=True)
    return tp.LoopConfig(role="dev", worktree=str(wt), read_roots=[str(tmp_path / "docs")])


def ev(tool, **ti):
    return {"tool_name": tool, "tool_input": ti}


@pytest.mark.parametrize("cmd", ["sudo ls", "curl https://example.com", "git push", "git commit -m x",
                                 "pip install requests", "crontab -l", "pm2 restart all", "claude -p hi",
                                 "echo ok; reboot", "git -C . reset --hard"])
def test_bash_denied(cfg, cmd):
    assert tp.decide(cfg, ev("Bash", command=cmd))["permissionDecision"] == "deny"


def test_bash_allowed_is_rewritten_into_jail(cfg):
    out = tp.decide(cfg, ev("Bash", command="python -m pytest -q"))
    assert out["permissionDecision"] == "allow"
    argv = shlex.split(out["updatedInput"]["command"])
    assert argv[0] == "bwrap" and "--unshare-all" in argv and argv[-1] == "python -m pytest -q"


def test_git_read_only_allowed(cfg):
    assert tp.decide(cfg, ev("Bash", command="git diff HEAD~1"))["permissionDecision"] == "allow"


def test_planner_cannot_run_or_write(cfg):
    cfg.role = "pm"
    assert tp.decide(cfg, ev("Bash", command="ls"))["permissionDecision"] == "deny"
    assert tp.decide(cfg, ev("Write", file_path="src/a.py"))["permissionDecision"] == "deny"


def test_write_confined_to_worktree_and_symlink_escape_blocked(cfg, tmp_path):
    assert tp.decide(cfg, ev("Write", file_path="src/a.py"))["permissionDecision"] == "allow"
    assert tp.decide(cfg, ev("Write", file_path=str(tmp_path / "x.py")))["permissionDecision"] == "deny"
    (Path(cfg.worktree) / "link").symlink_to(tmp_path)
    assert tp.decide(cfg, ev("Write", file_path="link/x.py"))["permissionDecision"] == "deny"
    assert tp.decide(cfg, ev("Edit", file_path=".git/config"))["permissionDecision"] == "deny"


def test_qa_writes_only_its_report_folder(cfg):
    cfg.role = "qa"
    assert tp.decide(cfg, ev("Write", file_path="src/a.py"))["permissionDecision"] == "deny"
    assert tp.decide(cfg, ev("Write", file_path=".loop/qa/report.md"))["permissionDecision"] == "allow"


def test_reads_confined_and_secrets_refused(cfg, tmp_path):
    assert tp.decide(cfg, ev("Read", file_path="src/a.py"))["permissionDecision"] == "allow"
    assert tp.decide(cfg, ev("Read", file_path=str(tmp_path / "docs" / "rules.md")))["permissionDecision"] == "allow"
    assert tp.decide(cfg, ev("Read", file_path="/etc/passwd"))["permissionDecision"] == "deny"
    assert tp.decide(cfg, ev("Read", file_path=".env"))["permissionDecision"] == "deny"
    assert tp.decide(cfg, ev("Glob", pattern="../**"))["permissionDecision"] == "deny"


@pytest.mark.parametrize("tool", ["Agent", "WebFetch", "WebSearch", "mcp__mail__send"])
def test_blocked_tools(cfg, tool):
    assert tp.decide(cfg, ev(tool))["permissionDecision"] == "deny"


def test_unknown_tool_falls_back_to_default_permissions(cfg):
    assert tp.decide(cfg, ev("TodoWrite")) is None


def test_secret_match_is_by_file_name_not_by_folder(tmp_path):
    wt = tmp_path / "secret-project" / "wt"
    (wt / "src").mkdir(parents=True)
    c = tp.LoopConfig(role="dev", worktree=str(wt))
    assert tp.decide(c, ev("Read", file_path="src/a.py"))["permissionDecision"] == "allow"
    assert tp.decide(c, ev("Read", file_path="src/client_secret.json"))["permissionDecision"] == "deny"
