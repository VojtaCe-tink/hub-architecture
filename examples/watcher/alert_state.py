"""Two small patterns that keep cron watchers quiet: report once, report recovery, never lose a report.

1. `update_health` is for checks that are either OK or failing (a service, a backup, a disk).
   - A check must fail `fails_before_alert` runs in a row before anyone is told (no flapping).
   - It alerts once per outage, and once more when it recovers.
   - If sending the message fails, `rollback` flips the flags back, so the next run retries.
2. `new_events` is for things that appear once (a new grade, a new exam date, a parcel).
   - Each item gets a stable fingerprint from the fields that matter.
   - Only unseen fingerprints are returned. The seen set is pruned by age, so it does not grow forever.

Both functions are pure: state in, state out. The cron script around them does the I/O
(probe, send, atomic write of the state file). That makes them easy to test without a network.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Iterable, Mapping


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    label: str
    detail: str = ""


def update_health(state: dict, results: Mapping[str, CheckResult], fails_before_alert: int = 2,
                  interval_min: int = 5) -> tuple[dict, list[str], list[str]]:
    """Return (new_state, messages, flipped_names). Does not mutate the input state."""
    new: dict = {}
    messages: list[str] = []
    flipped: list[str] = []
    for name, res in results.items():  # checks that no longer exist are dropped, not shown as OK forever
        old = state.get(name, {})
        fails = old.get("fails", 0)
        alerted = old.get("alerted", False)
        if res.ok:
            if alerted:
                messages.append(f"{res.label}: back to normal.")
                flipped.append(name)
            fails, alerted = 0, False
        else:
            fails += 1
            if fails >= fails_before_alert and not alerted:
                detail = f" ({res.detail})" if res.detail else ""
                messages.append(f"{res.label}: failing for {fails * interval_min} min{detail}.")
                alerted = True
                flipped.append(name)
        new[name] = {"ok": res.ok, "fails": fails, "alerted": alerted, "detail": res.detail[:120]}
    return new, messages, flipped


def rollback(state: dict, flipped: Iterable[str]) -> dict:
    """Message was not delivered: undo the 'alerted' flips so the next run sends it again."""
    out = {k: dict(v) for k, v in state.items()}
    for name in flipped:
        out[name]["alerted"] = not out[name]["alerted"]
    return out


def fingerprint(item: Mapping, keys: Iterable[str]) -> str:
    """Stable id from selected fields. Order of keys in the item does not matter."""
    picked = {k: item.get(k) for k in sorted(keys)}
    raw = json.dumps(picked, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def new_events(items: Iterable[Mapping], seen: Mapping[str, float], keys: Iterable[str], now: float,
               keep_days: float = 60) -> tuple[list[Mapping], dict[str, float]]:
    """Return (items never reported before, updated seen map {fingerprint: first_seen_ts}).

    Save the returned map only after the message was delivered; otherwise keep the old one.
    """
    keys = list(keys)
    horizon = now - keep_days * 86400
    out_seen = {fp: ts for fp, ts in seen.items() if ts >= horizon}
    fresh = []
    for item in items:
        fp = fingerprint(item, keys)
        if fp in out_seen:
            continue
        out_seen[fp] = now
        fresh.append(item)
    return fresh, out_seen
