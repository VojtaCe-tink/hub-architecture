#!/usr/bin/env python3
"""One-time approval page: a fixed command runs only after a human clicks "Confirm".

Usage:
    confirm_action.py "Human-readable description" [--minutes 20] [--host 127.0.0.1] -- <command> [args...]

How it works
- The agent prepares the exact command in advance. The page accepts no input except yes/no,
  so nothing the agent (or anyone else) sends later can change what will run.
- The URL contains a random token. Any other path returns 404.
- The command runs at most once. After it runs, after a refusal or after the timeout,
  the server shuts down.
- Bind it to an address that only you can reach (localhost behind an SSH tunnel, or a
  private VPN interface). It is not meant to face the internet.
- stdout gets only the URL and the final state: EXECUTED rc=N, CANCELLED or EXPIRED.
  The agent reads that state; it never sees a "yes" it could fake.
"""
from __future__ import annotations

import argparse
import html
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Sequence

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess]

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<title>Confirm action</title><style>
body{{font:17px/1.45 system-ui,sans-serif;max-width:520px;margin:24px auto;padding:0 16px}}
pre{{white-space:pre-wrap;word-break:break-all;border:1px solid #ccc;border-radius:8px;padding:10px}}
button{{padding:12px 18px;font-weight:600}}
</style></head><body>{body}</body></html>"""


def default_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=300)


class Gate:
    """State of one approval. Thread-safe: two quick clicks still run the command once."""

    def __init__(self, label: str, cmd: Sequence[str], runner: Runner = default_runner):
        self.label = label
        self.cmd = list(cmd)
        self.runner = runner
        self.token = secrets.token_urlsafe(24)
        self.done = threading.Event()
        self.state = "EXPIRED"
        self._lock = threading.Lock()

    def decide(self, answer: str) -> tuple[str, str]:
        """Apply one answer. Returns (state, output). Only the exact body 'a=yes' executes."""
        with self._lock:
            if self.done.is_set():
                return "GONE", ""
            if answer != "a=yes":
                self.state = "CANCELLED"
                self.done.set()
                return self.state, ""
            proc = self.runner(self.cmd)
            self.state = f"EXECUTED rc={proc.returncode}"
            self.done.set()
            return self.state, (proc.stdout or "") + (proc.stderr or "")


def make_handler(gate: Gate):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a pre-connecting mobile browser must not block the page

        def log_message(self, *args):  # keep stdout clean for the agent
            pass

        def _send(self, code: int, body: str) -> None:
            data = PAGE.format(body=body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _valid(self) -> bool:
            return secrets.compare_digest(self.path, "/" + gate.token) and not gate.done.is_set()

        def do_GET(self):
            if not self._valid():
                return self._send(404, "<p>Not found.</p>")
            self._send(200, f"""<h1>{html.escape(gate.label)}</h1>
<p>Confirming runs exactly this command once:</p><pre>{html.escape(" ".join(gate.cmd))}</pre>
<form method="post"><button name="a" value="no">Cancel</button>
<button name="a" value="yes">Confirm and run</button></form>""")

        def do_POST(self):
            if not self._valid():
                return self._send(404, "<p>Not found.</p>")
            length = min(int(self.headers.get("Content-Length") or 0), 256)
            answer = self.rfile.read(length).decode("utf-8", "replace")
            state, output = gate.decide(answer)
            if state == "GONE":
                return self._send(404, "<p>Not found.</p>")
            if state == "CANCELLED":
                return self._send(200, "<p>Cancelled. Nothing was run.</p>")
            self._send(200, f"<p>{html.escape(state)}</p><pre>{html.escape(output[-1500:]) or '(no output)'}</pre>")

    return Handler


def serve(gate: Gate, host: str, minutes: float) -> str:
    srv = ThreadingHTTPServer((host, 0), make_handler(gate))
    print(f"URL: http://{host}:{srv.server_address[1]}/{gate.token}", flush=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    gate.done.wait(minutes * 60)
    srv.shutdown()
    return gate.state


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--" not in argv:
        print(__doc__, file=sys.stderr)
        return 2
    cut = argv.index("--")
    parser = argparse.ArgumentParser()
    parser.add_argument("label")
    parser.add_argument("--minutes", type=float, default=20)
    parser.add_argument("--host", default="127.0.0.1")
    opts = parser.parse_args(argv[:cut])
    cmd = argv[cut + 1:]
    if not cmd:
        print("missing command after --", file=sys.stderr)
        return 2
    print(serve(Gate(opts.label, cmd), opts.host, opts.minutes), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
