"""Copy the Pi's event logs to this Mac, so a run can be read after the Pi is off (ADR-060).

    uv run python -m bench.pi_logs                 # copy new and grown event logs, list the new runs
    uv run python -m bench.pi_logs --report        # and print the newest copied run's report
    uv run python -m bench.pi_logs --host pi.local # another host name for the Pi

Only ``events-*.jsonl`` come over: text events, never audio. They land in this Mac's ``logs/``,
which git ignores, so ``bench.run_report <run id>`` reads them like a local run. Nothing on the
Pi changes. Uses ``rsync`` over the same ssh login as the rest of the Pi work.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from bench.run_report import LOGS_DIR, build_report, load_events, print_list, print_report

PI_HOST = "raspberrypi.local"
PI_LOGS = "quielq-full-duplex-voice-agent/logs/"  # under the Pi user's home
SSH = "ssh -o ConnectTimeout=8 -o BatchMode=yes"


def rsync_command(host: str, dest: Path) -> list[str]:
    """Event logs only, copied when new or grown, nothing deleted on either side."""
    return ["rsync", "-a", "--itemize-changes", "-e", SSH,
            "--include=events-*.jsonl", "--exclude=*", f"{host}:{PI_LOGS}", f"{dest}/"]  # fmt: skip


def copied(itemized: str) -> list[str]:
    """The file names rsync says it sent, from ``--itemize-changes`` lines such as ``>f+++++++++ name``."""
    names = []
    for line in itemized.splitlines():
        flags, _, name = line.partition(" ")
        if flags.startswith(">f") and name.startswith("events-") and name.endswith(".jsonl"):
            names.append(name)
    return names


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default=PI_HOST)
    ap.add_argument("--report", action="store_true", help="print the newest copied run's report")
    args = ap.parse_args(argv)
    if not shutil.which("rsync"):
        print("rsync is not installed on this machine", file=sys.stderr)
        return 1
    LOGS_DIR.mkdir(exist_ok=True)
    done = subprocess.run(rsync_command(args.host, LOGS_DIR), capture_output=True, text=True)
    if done.returncode:
        lines = done.stderr.strip().splitlines()
        reason = next((l for l in lines if l.startswith("ssh:")), lines[0] if lines else f"rsync exit {done.returncode}")
        print(f"could not copy from {args.host}: {reason}. Is the Pi on and on this network?", file=sys.stderr)
        return 1
    names = sorted(copied(done.stdout))
    if not names:
        print(f"nothing new on {args.host}")
        return 0
    print(f"copied {len(names)} event log(s) from {args.host} into {LOGS_DIR}")
    paths = [LOGS_DIR / n for n in names]
    print_list(paths)
    if args.report:
        newest = paths[-1]
        print()
        print_report(build_report(newest), load_events(newest), show_all=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
