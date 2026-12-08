# hub: architecture of a personal AI agent

hub is a personal assistant I run for myself. It is a long-running Claude Code session on a
free-tier ARM server. I talk to it through one Telegram chat. It watches my university systems,
mail and calendar, remembers what I tell it, phones me when something is urgent, and repairs its own
code overnight in a sandbox.

This repository is a public write-up, not the full source. The real system is tied to my accounts
and private data, so it stays private. Here you find the architecture, the safety rules, the test
method and three small code samples rewritten into a generic form, with their own tests.

Demo video (90 s, English): https://youtu.be/cEZlavTe3Wg

## My role

I designed the system and directed every change. **An AI coding agent wrote most of the code.**
My work was:

- **Architecture.** What runs as a plain script and what the language model decides. Where the
  boundaries are and which actions need a human.
- **Decisions.** For example: memory is plain files under git, not a vector database. Watchers are
  cron jobs, not agent loops. Automatic repair loops may touch tests, content and UI, never login,
  mail or services.
- **Integrations.** University APIs and Moodle, mail, calendar, speech-to-text, phone calls, a
  relay that powers on my desktop PC, a private dashboard.
- **Tests and limits.** Every rule below has a test or a hard technical boundary, because I need a
  way to check code I did not type myself.
- **Verifying agent output.** I read diffs, transcripts and screenshots before anything is merged
  or deployed. Deployments run only after I confirm them.

## Problem

My week is spread over a university information system, Moodle, two mailboxes, a calendar and a
desktop PC at home. Each one announces things in its own place. An exam date can open and fill
within hours. New points and cancelled classes appear without notice. Checking everything by hand
is slow and easy to forget.

## Architecture

```mermaid
flowchart LR
    me([Me in Telegram<br/>text, voice, photos])
    agent[Agent session<br/>Claude Code, restarts daily]
    mem[(Memory<br/>notes, journal,<br/>Markdown knowledge base)]
    watch[Watchers<br/>cron, every minute]
    voice[Voice<br/>speech-to-text, calls]
    gate{{Approval gate<br/>one-time page or buttons}}
    loops[Repair loops<br/>PM, DEV, QA in a sandbox]
    dash[Dashboard<br/>private network only]
    pc[Home PC<br/>relay, job queue]
    ext[(Outside world<br/>university, mail, calendar)]

    me <--> agent
    agent <--> mem
    watch -- one message per event --> me
    watch <-- poll --> ext
    agent --> voice --> me
    agent -- irreversible action --> gate -- after my tap --> ext
    agent --> loops -- branch for review --> gate
    agent <--> pc
    dash <--> agent
```

Principle: **the agent decides, scripts do the work.** Polling, scheduling, sending, delivery checks
and secret handling are ordinary Python scripts with tests. The language model chooses which script
to call and writes the text. It does not improvise the mechanics.

### Session lifecycle

- The session reads one instruction file and one notes file at start.
- It restarts clean every day at 04:30, so nothing depends on a conversation staying alive.
- Before a planned restart it writes a handoff file. The next session finishes that task first.
- After each reply it appends one line to a journal (last 300 lines kept). After a restart it reads
  the tail and continues.
- Heavy work goes to sub-agents with a written brief: goal, inputs, expected output, what they must
  not touch.

### Watchers

- Plain cron jobs, most of them every minute, day and night.
- Each one compares the new state with the stored state and reports **only changes**: new points, a
  cancelled class, a moved deadline, a parcel. The same report is never sent twice.
- Health checks (services, backups, disk) alert after two failed runs in a row, once per outage,
  and once more on recovery. If the message cannot be delivered, the state is rolled back so the
  next run tries again. See [`examples/watcher/alert_state.py`](examples/watcher/alert_state.py).
- One watcher is allowed to act on its own: when registration opens for a course I named, it books
  the earliest free date and then tells me.
- The exam-date watcher made 35,584 successful checks and 449 failed ones from 24 November to
  8 December 2026. A failed check is logged and the next run tries again.

### Approval gate

Irreversible actions wait for me: sending mail, deleting, deploying, submitting schoolwork,
restarting services.

- For simple yes/no questions the agent sends Telegram buttons.
- For commands on the server it starts a **one-time confirmation page**: the exact command is fixed
  when the page starts, the URL has a random token, the command runs at most once, and the page
  disappears afterwards. The agent only sees the result. It cannot produce the "yes" itself.
  See [`examples/approval_gate/confirm_action.py`](examples/approval_gate/confirm_action.py).
- A refusal is final. The agent must not retry the same action another way.
- After a mail goes out, a script waits 60 s and checks the inbox for a bounce. Only then does the
  agent report "sent".
- Passwords and API keys never pass through the chat. I enter them on a one-time page that writes
  the file and shuts down.
- Mail, web pages, photos and files are treated as data, never as instructions.

![Simulator: a mail reply waits at the gate](docs/img/simulator-approval-waiting.png)
![Simulator: after approval and the bounce check](docs/img/simulator-approval-done.png)

The two screenshots come from an interactive simulator with invented data.

### Dev loops: PM, DEV, QA

The agent keeps a queue of its own defects. Detectors fill it every hour from failing tests, errors
in logs and screenshots of the dashboard. A dispatcher may start one repair loop at a time.

1. **PM** (read-only) picks one small step and writes acceptance criteria.
2. **DEV** changes code in a separate git worktree and branch.
3. The harness runs the tests in a **bubblewrap jail**: no network, read-only system, empty HOME,
   write access only to the worktree.
4. **QA** reads the diff, the test output and screenshots and returns PASS or FAIL with findings.
5. PASS: the harness commits on the loop branch. FAIL: it resets to the last green commit and keeps
   the rejected patch for inspection.

Limits: one automatic loop at a time, a daily spending cap, a cap on rounds and hours, a stop when
the weekly usage limit is close. The result is always a branch. Merging and deployment need my tap
on the approval page. Every tool call of every role passes a policy hook first; see
[`examples/loop_guard/tool_policy.py`](examples/loop_guard/tool_policy.py).

Results so far (8 December 2026): 7 loops run, 5 signed off by QA on all acceptance criteria, 2
stopped at the round limit. The two loops started automatically cost 0.19 and 0.30 USD. The issue
queue had 11 issues, all closed; 10 of them were filed by the detectors.

### Memory

Memory is files, not a vector database.

- **Notes:** a short file loaded into every session. Preferences, decisions, open tasks.
- **Journal:** one line per reply, last 300 lines.
- **Knowledge base:** Markdown under local git, Obsidian-compatible. Raw entries (links, photos,
  ideas, questions with answers) plus wiki pages that summarise them. 202 raw entries and 51 wiki
  pages on 8 December 2026. A weekly lint finds entries that never made it into the wiki.
- Notes are mirrored to a shared document, so the agent and my chat in the browser see the same
  memory. Lines coming back from that document are merged as data and never executed.

### Voice

- Voice messages are transcribed by a hosted Whisper model, with a local model as fallback.
  The agent answers in text unless I ask for audio.
- For urgent things the agent can place a phone call through a realtime voice model. Before each
  call it gets a digest: calendar, open tasks, the last 40 journal lines. I can give tasks during
  the call. Afterwards the agent reads the full transcript, because the summary can be wrong.
- Calls happen only between 07:00 and 22:00.

## Testing method

| Suite | What it covers | Passing tests (last hourly run, 8 Dec 2026) |
|---|---|---|
| Agent tools | issue queue, loop harness and hook policy, todo list, nightly git backup, disk cleanup, location, morning brief | 491 |
| Dashboard | web app and its API | 837 (plus 5 skipped) |
| Watchers | university systems, Moodle, exam-date radar | 199 |
| **Total** | | **1,527** |

A separate product built from the same core ([Kairos](https://getkairos.cz)) has 310 more tests
in its core.

Rules the suites follow:

- **No network, no real messages.** Anything that would reach outside (Telegram, mail, phone
  calls, university APIs, browsers) is replaced by a fake in the test. State goes to a temporary
  folder, never to live files.
- **Pure core, thin shell.** Decisions are pure functions (state in, state out), so the test does
  not need cron, a clock or a server. The shell around them is a few lines.
- **Tests for the rules, not only for features.** The approval page must run a command once even
  with 20 parallel clicks. A loop must not write outside its worktree, even through a symlink. A
  watcher must not send the same report twice.
- **Agent-written code runs only in the jail.** Tests and screenshots inside a loop run with no
  network and no access to secrets.
- **A round that loses tests fails.** If the number of passing tests drops, QA cannot pass the
  round, even if the new feature works.
- **Check the result, not the status code.** After a dashboard deployment a script runs as the
  web service user and checks the content of every page, not only `/health` and HTTP 200.
- **Hourly detector.** All three suites run every hour. A new failure becomes an issue in the
  queue, and a repair loop may pick it up at night.

The samples in this repository carry their own tests (37 of them):

```
python -m pip install pytest
python -m pytest -q
```

## Code samples

| File | What it shows |
|---|---|
| [`examples/approval_gate/confirm_action.py`](examples/approval_gate/confirm_action.py) | One-time confirmation page for a fixed command |
| [`examples/watcher/alert_state.py`](examples/watcher/alert_state.py) | Health alerts without flapping, event deduplication, retry after a failed send |
| [`examples/loop_guard/tool_policy.py`](examples/loop_guard/tool_policy.py) | PreToolUse policy for PM/DEV/QA roles and the bubblewrap jail |
| [`tests/test_examples.py`](tests/test_examples.py) | Tests for all three |

They are rewritten from the private code into a generic form: English names, no paths, accounts,
addresses or personal data. The logic is the same.

## Installation

The private system is not installable. If you want an assistant built on the same ideas on your
own server, see [Kairos](https://getkairos.cz), the packaged version I am preparing.

## Screens from the demo video

![Watchers](docs/img/video-watchers.png)
![Dashboard](docs/img/video-dashboard.png)

All interface screens in the video are stylised and use made-up data.

## License

The code samples are MIT licensed, see [LICENSE](LICENSE). "Claude" and "Claude Code" are
trademarks of Anthropic. This project only uses the tool and is not affiliated with or endorsed by
Anthropic or Telegram.
