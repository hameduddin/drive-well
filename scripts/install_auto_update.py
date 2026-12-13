#!/usr/bin/env python3
"""Schedule 'drivewell data update' to run daily, so prices and rates stay fresh.

    python3 scripts/install_auto_update.py              # daily at 04:30
    python3 scripts/install_auto_update.py --time 06:15
    python3 scripts/install_auto_update.py --dry-run    # show what would be installed
    python3 scripts/install_auto_update.py --uninstall

macOS: a launchd agent (~/Library/LaunchAgents/com.drivewell.update.plist).
Linux: a line in your crontab.  Windows: a Task Scheduler task.
API keys: put them in ~/.config/drivewell/env (KEY=VALUE lines), not in the schedule.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
LABEL = "com.drivewell.update"
LEGACY_LABEL = "com.tripfuel.update"
CRON_TAG = "# drivewell-auto-update"
LEGACY_CRON_TAG = "# tripfuel-auto-update"
WIN_TASK = "drivewell-update"
LEGACY_WIN_TASK = "tripfuel-update"


def command() -> list[str]:
    return [sys.executable, "-m", "drivewell", "data", "update"]


def mac(hour: int, minute: int, uninstall: bool, dry: bool) -> None:
    agents = Path.home() / "Library" / "LaunchAgents"
    plist = agents / f"{LABEL}.plist"
    legacy = agents / f"{LEGACY_LABEL}.plist"
    log = Path.home() / "Library" / "Logs" / "drivewell-update.log"
    domain = f"gui/{os.getuid()}"
    if legacy.exists():
        run(["launchctl", "bootout", domain, str(legacy)], dry, check=False)
        print(f"remove {legacy}")
        if not dry:
            legacy.unlink()
    if uninstall:
        run(["launchctl", "bootout", domain, str(plist)], dry, check=False)
        print(f"remove {plist}")
        if not dry and plist.exists():
            plist.unlink()
        return
    data = {"Label": LABEL, "ProgramArguments": command(), "WorkingDirectory": str(PROJECT),
            "StartCalendarInterval": {"Hour": hour, "Minute": minute},
            "StandardOutPath": str(log), "StandardErrorPath": str(log), "RunAtLoad": False}
    print(f"write {plist}:\n{plistlib.dumps(data).decode()}")
    if not dry:
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_bytes(plistlib.dumps(data))
    run(["launchctl", "bootout", domain, str(plist)], dry, check=False)
    run(["launchctl", "bootstrap", domain, str(plist)], dry)
    print(f"log: {log}")


def linux(hour: int, minute: int, uninstall: bool, dry: bool) -> None:
    current = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    lines = [l for l in (current.stdout.splitlines() if current.returncode == 0 else [])
             if CRON_TAG not in l and LEGACY_CRON_TAG not in l]
    if not uninstall:
        log = Path.home() / ".cache" / "drivewell" / "update.log"
        cmd = " ".join(f"'{c}'" for c in command())
        lines.append(f"{minute} {hour} * * * cd '{PROJECT}' && {cmd} >> '{log}' 2>&1 {CRON_TAG}")
    text = "\n".join(lines) + "\n"
    print(f"crontab will be:\n{text}")
    if not dry:
        subprocess.run(["crontab", "-"], input=text, text=True, check=True)


def windows(hour: int, minute: int, uninstall: bool, dry: bool) -> None:
    if uninstall:
        run(["schtasks", "/Delete", "/TN", WIN_TASK, "/F"], dry, check=False)
        run(["schtasks", "/Delete", "/TN", LEGACY_WIN_TASK, "/F"], dry, check=False)
        return
    action = f'cmd /c cd /d "{PROJECT}" && "{sys.executable}" -m drivewell data update'
    run(["schtasks", "/Create", "/SC", "DAILY", "/TN", WIN_TASK, "/TR", action,
         "/ST", f"{hour:02d}:{minute:02d}", "/F"], dry)


def run(cmd: list[str], dry: bool, check: bool = True) -> None:
    print("run " + " ".join(cmd))
    if not dry:
        subprocess.run(cmd, check=check, capture_output=not check)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--time", default="04:30", help="daily run time, HH:MM (local)")
    p.add_argument("--uninstall", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="print what would change; change nothing")
    args = p.parse_args()
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", args.time)
    if not m:
        p.error("--time must be HH:MM")
    hour, minute = int(m[1]), int(m[2])
    installer = {"darwin": mac, "win32": windows}.get(sys.platform, linux)
    installer(hour, minute, args.uninstall, args.dry_run)
    if not args.dry_run and not args.uninstall:
        print("installed. Check later with: python3 -m drivewell data status")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
