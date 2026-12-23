#!/usr/bin/env python3
"""Show a download or a wait started outside JarvisOS in the Runtime screen.

Usage:
  python3 scripts/track_activity.py download LABEL PATH TOTAL_BYTES [--by NAME]
  python3 scripts/track_activity.py wait LABEL [--minutes N | --until ISO] [--by NAME] [-- COMMAND ...]

``download`` starts nothing: it follows the bytes that arrive in PATH (a file or a folder) until TOTAL_BYTES.
``wait`` runs COMMAND and shows it until it ends; without COMMAND it records a clock and returns at once.
Records are path-free JSON files under <control_root>/downloads and <control_root>/waits.
"""

from __future__ import annotations

import argparse
import secrets
import subprocess
import sys
import threading
import time
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_file import Rate, control_root, downloads_dir, iso, now_utc, write_json_atomic  # noqa: E402

POLL_SECONDS = 2.0
HEARTBEAT_SECONDS = 30.0
GIVE_UP_SECONDS = 6 * 3600.0
KEEP_SECONDS = 30 * 86400.0


def arrived(path: Path) -> int:
    """Bytes of PATH plus its unfinished pieces (PATH.part, PATH.parts/); ``.tmp`` copies and links do not count."""
    roots = [path] if path.is_dir() else [path, path.with_name(path.name + ".part"), path.with_name(path.name + ".parts")]
    total = 0
    for root in roots:
        for item in root.rglob("*") if root.is_dir() else [root]:
            try:
                if item.is_file() and not item.is_symlink() and item.suffix != ".tmp":
                    total += item.stat().st_size
            except OSError:
                continue  # a piece merged away between the listing and the read
    return total


def new_record(prefix: str, label: str, by: str) -> dict[str, Any]:
    started = now_utc()
    return {"id": f"{prefix}-{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}", "label": label, "by": by,
            "state": "running", "reason": None, "started_at": iso(started), "ended_at": None}


def follow_download(label: str, path: Path, total: int, by: str, *, poll: float = POLL_SECONDS,
                    give_up: float = GIVE_UP_SECONDS) -> int:
    record = {**new_record("d", label, by), "bytes_done": 0, "bytes_total": total, "bytes_per_second": None}
    target = downloads_dir() / f"{record['id']}.json"
    rate, best, moved = Rate(window=20.0), -1, time.monotonic()
    while True:
        done, now = min(arrived(path), total), time.monotonic()
        if done != best:
            best, moved = done, now
        record.update(bytes_done=done, bytes_per_second=rate.add(now, done))
        if done >= total:
            record.update(state="succeeded", ended_at=iso(now_utc()))
        elif now - moved > give_up:
            record.update(state="failed", reason="no bytes arrived", ended_at=iso(now_utc()))
        write_json_atomic(target, record)
        if record["state"] != "running":
            return 0 if record["state"] == "succeeded" else 1
        time.sleep(poll)


def follow_wait(label: str, until: datetime | None, by: str, command: list[str]) -> int:
    record = {**new_record("w", label, by), "until": iso(until) if until else None, "watched": bool(command)}
    target = control_root() / "waits" / f"{record['id']}.json"
    write_json_atomic(target, record)
    for old in target.parent.glob("*.json"):
        with suppress(OSError):
            if time.time() - old.stat().st_mtime > KEEP_SECONDS:
                old.unlink()
    if not command:
        return 0
    ended = threading.Event()

    def beat() -> None:
        while not ended.wait(HEARTBEAT_SECONDS):
            write_json_atomic(target, record)

    heart = threading.Thread(target=beat, daemon=True)
    heart.start()
    code = 1
    try:
        code = subprocess.run(command, check=False).returncode
    finally:
        ended.set()
        heart.join()
        write_json_atomic(target, {**record, "state": "succeeded" if code == 0 else "failed", "ended_at": iso(now_utc())})
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    kinds = parser.add_subparsers(dest="kind", required=True)
    download = kinds.add_parser("download")
    download.add_argument("label")
    download.add_argument("path", type=Path)
    download.add_argument("total", type=int)
    wait = kinds.add_parser("wait")
    wait.add_argument("label")
    when = wait.add_mutually_exclusive_group()
    when.add_argument("--minutes", type=float)
    when.add_argument("--until", type=datetime.fromisoformat)
    for kind in (download, wait):
        kind.add_argument("--by", default="Claude")
    given = list(sys.argv[1:] if argv is None else argv)
    cut = given.index("--") if "--" in given else len(given)
    args, command = parser.parse_args(given[:cut]), given[cut + 1:]
    if args.kind == "download":
        if args.total <= 0 or command:
            parser.error("download needs a positive size and no command")
        return follow_download(args.label, args.path, args.total, args.by)
    until = args.until.astimezone() if args.until else None
    if args.minutes is not None:
        until = now_utc() + timedelta(minutes=args.minutes)
    if until is None and not command:
        parser.error("a wait needs a time or a command")
    return follow_wait(args.label, until, args.by, command)


if __name__ == "__main__":
    sys.exit(main())
