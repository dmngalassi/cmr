"""Bring the live (paper) books up to date (strategies/live_log.py, config/live_book.yaml).

Runs every day after the price job (config/schedule.yaml). By hand, from the repo root:
    python -m runners.run_live_book            # every live book: new days, seals, proofs of time
    python -m runners.run_live_book --verify   # check the seals only, write nothing
A day already in the log is never recalculated, so it can be run as many times as wanted.
"""

import argparse

from strategies.live_log import day_folders, load_live_config, run_live_book, stamp_log, verify_log


def run_live_books(names: list[str] | None = None, source: str = "live") -> dict[str, list[str]]:
    """Run each live book. One that fails does not stop the others; the job then ends with the error."""
    written, errors = {}, []
    for name in names or list(load_live_config()["live_books"]):
        try:
            written[name] = run_live_book(name, source)
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            continue
        try:
            stamp_log(name)
        except Exception as exc:                 # no proof today: the log is written, the proof is asked next run
            print(f"{name}: proofs of time not updated ({type(exc).__name__}: {exc})")
    if errors:
        raise RuntimeError("Live book failed.\n" + "\n".join(errors))
    return written


def verify_live_books(names: list[str] | None = None) -> bool:
    """Print the state of the seals; True when every log is intact."""
    ok = True
    for name in names or list(load_live_config()["live_books"]):
        problems = verify_log(name)
        ok &= not problems
        print(f"{name}: {len(day_folders(name))} days, " + ("seals intact" if not problems else "PROBLEMS"))
        for problem in problems:
            print(f"  ! {problem}")
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", action="store_true", help="check the seals only")
    if parser.parse_args().verify:
        raise SystemExit(0 if verify_live_books() else 1)
    run_live_books()
