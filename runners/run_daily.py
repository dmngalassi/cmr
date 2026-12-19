"""Daily data automation: run the jobs in config/schedule.yaml that are due today.

Fired by Windows Task Scheduler (see useful_info/automation.md). By hand, from the repo root:
    python -m runners.run_daily                     # jobs due today
    python -m runners.run_daily --dry-run           # show what would run, run nothing
    python -m runners.run_daily --only eia_demand,jodi_production --force   # ignore days/only_if_changed

Each job is isolated: a failure is logged and the next job still runs. Output goes to the console
and to logs/YYYY-MM-DD.log, ending with one status line per job. Exit code 1 if any job failed.
"""

import argparse
import os
import glob
import importlib
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from time import perf_counter

import yaml
from dotenv import load_dotenv

from utils.paths import get_config_root, get_project_root

WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_DAYS = WEEKDAYS[:5]


class _Tee:
    """Write to several streams at once (console + log file)."""

    def __init__(self, *streams):
        self.streams = streams

    def write(self, text):
        for stream in self.streams:
            stream.write(text)

    def flush(self):
        for stream in self.streams:
            stream.flush()


def _load_jobs() -> dict:
    with open(get_config_root() / "schedule.yaml", encoding="utf-8") as handle:
        return yaml.safe_load(handle)["jobs"]


def _resolve(target: str):
    module_name, func_name = target.split(":")
    return getattr(importlib.import_module(module_name), func_name)


def _snapshot(patterns: list[str]) -> dict:
    """{file: (mtime, size)} for every file matching the job's output globs."""
    root = get_project_root()
    files = {}
    for pattern in patterns:
        for path in glob.glob(str(root / pattern)):
            stat = os.stat(path)
            files[path] = (stat.st_mtime, stat.st_size)
    return files


def _skip_reason(job: dict, today: str, changed: set, force: bool) -> str | None:
    if force:
        return None
    if today not in job.get("days", DEFAULT_DAYS):
        return f"not scheduled on {today}"
    deps = job.get("only_if_changed")
    if deps and not changed.intersection(deps):
        return f"no new data from {', '.join(deps)}"
    return None


def _run_job(name: str, job: dict) -> tuple[str, bool]:
    """Run one job. Returns (status, changed)."""
    outputs = job.get("outputs", [])
    before = _snapshot(outputs)
    for target in job["run"]:
        print(f"--> {target}")
        _resolve(target)()
    if not outputs:
        return "ok", True  # derived steps: if they ran, their outputs moved
    changed = _snapshot(outputs) != before
    return ("ok, new data" if changed else "ok, no new data"), changed


def run_daily(only: list[str] | None = None, force: bool = False, dry_run: bool = False) -> dict:
    """Run today's due jobs. Returns {job: status}."""
    # Task Scheduler does not get VS Code's envFile, so load .env here for every job.
    load_dotenv(get_project_root() / ".env")
    jobs = _load_jobs()
    if only:
        unknown = [name for name in only if name not in jobs]
        if unknown:
            raise KeyError(f"Unknown jobs {unknown}. Choose from {list(jobs)}.")
        jobs = {name: job for name, job in jobs.items() if name in only}

    today = WEEKDAYS[datetime.now().weekday()]
    changed: set[str] = set()
    results: dict[str, str] = {}
    start = perf_counter()
    print(f"run_daily {datetime.now():%Y-%m-%d %H:%M} ({today}), {len(jobs)} jobs")

    for name, job in jobs.items():
        reason = _skip_reason(job, today, changed, force)
        if reason:
            results[name] = f"skipped ({reason})"
            continue
        if dry_run:
            results[name] = "would run"
            changed.add(name)  # show dependents as if new data arrived
            continue
        print(f"\n=================== {name} ===================")
        job_start = perf_counter()
        try:
            status, did_change = _run_job(name, job)
            if did_change:
                changed.add(name)
        except Exception as exc:  # one job failing must not stop the others
            traceback.print_exc()
            status = f"FAILED: {type(exc).__name__}: {exc}"
        results[name] = f"{status} [{perf_counter() - job_start:.0f}s]"

    print("\n=================== SUMMARY ===================")
    width = max(len(name) for name in results) if results else 0
    for name, status in results.items():
        print(f"{name:<{width}}  {status}")
    print(f"Total {perf_counter() - start:.0f}s")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", help="comma-separated job names")
    parser.add_argument("--force", action="store_true", help="ignore days and only_if_changed")
    parser.add_argument("--dry-run", action="store_true", help="show the plan, run nothing")
    args = parser.parse_args()
    only = [name.strip() for name in args.only.split(",")] if args.only else None

    log_dir = get_project_root() / "logs"
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / f"{datetime.now():%Y-%m-%d}.log"
    with open(log_path, "a", encoding="utf-8") as log:
        tee_out, tee_err = _Tee(sys.stdout, log), _Tee(sys.stderr, log)
        with redirect_stdout(tee_out), redirect_stderr(tee_err):
            results = run_daily(only=only, force=args.force, dry_run=args.dry_run)
    return 1 if any(status.startswith("FAILED") for status in results.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
