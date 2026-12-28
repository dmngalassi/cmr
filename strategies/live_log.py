"""Log of the live (paper) book: one sealed folder per market day, written once and never changed.

    data/paper/<name>/
        _start/          copy of rules and settles at the start of the book (rules/, history.parquet, start.json)
        2027-01-04/
            trades.csv      what was done at the settle of the day (may be empty)
            positions.csv   open positions after the settle, with SL and TP
            orders.csv      what will be done at the next settle
            book.csv        one row: P&L, drawdown, VaR, stress, when it was calculated, rules used
            prices.csv      settles used for the first time (or revised) that day
            state.json      exact numbers carried to the next day
            seal.json       SHA-256 of the files above + SHA-256 of the previous seal
            seal.json.ots   proof of time (OpenTimestamps, on the Bitcoin blockchain)

How it proves that nothing was changed later:
  1. a changed number changes the hash of its file, which no longer matches seal.json;
  2. a rewritten seal.json breaks the seal of the next day, which holds its hash;
  3. rewriting the whole chain does not match the .ots proofs, whose time is on the blockchain.
What it does not prove: that a decision came before its settle. For that see calculated_at and days_late in book.csv:
when prices arrive late the proof is that rules and code were sealed before the start and give these same trades.

Anyone can check it: verify_log("mini_v1"), or drop seal.json and seal.json.ots on https://opentimestamps.org.

Example of book.csv, made-up numbers:
    valuedate   net_pnl  cum_pnl  drawdown  status  var95   calculated_at              days_late  rules_version
    12-01-2027  24300.0  81250.0  0.0       OK      412000  2027-01-14T10:52:10+01:00  2          3f9a1c0b77de
"""

import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import pandas as pd
import yaml

from backtest.io import DATE_FORMAT, load_px, load_strategies_config, resolve_params
from strategies.book import load_book_config
from strategies.live_book import Market, empty_state, process_day
from strategies.v1.curve_mom_pairs import PAIR_SETS, TICKERS
from utils.paths import get_config_root, get_data_root, get_project_root, get_px_root
from utils.savers import save_formatted_parquet


START = "_start"
SEAL, PROOF = "seal.json", "seal.json.ots"
PRICE_COLUMNS = ["valuedate", "ticker", "matkey", "mseries", "settle", "status"]
REVISION_DAYS = 45            # calendar days looked back for revised settles (the fetch re-reads 30)


# ------------------------------------------------------------------ config and paths
def load_live_config() -> dict:
    with (get_config_root() / "live_book.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)


def log_root(name: str) -> Path:
    return get_data_root() / "paper" / name


def day_folders(name: str) -> list[Path]:
    """Sealed days, oldest first (folder names are YYYY-MM-DD)."""
    root = log_root(name)
    return sorted(p for p in root.glob("[0-9]*") if p.is_dir()) if root.exists() else []


def _date(text) -> pd.Timestamp:
    return pd.to_datetime(text, format=DATE_FORMAT)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rule_files(name: str) -> dict[str, bytes]:
    """Content of what decides the trades of a live book: code files, plus its own parameters as params.json."""
    config, root = load_live_config(), get_project_root()
    cfg = config["live_books"][name]
    book = load_book_config(cfg["book"], cfg["variant"])
    lines = {f"{ln['ticker']} {ln['strategy']}/{ln['param_set']}":
             resolve_params(ln["strategy"], PAIR_SETS.get(ln["param_set"], ln["param_set"])) for ln in book["lines"]}
    params = {"live_book": cfg, "book": book, "global": load_strategies_config()["global"], "lines": lines}
    # Same line ends on every machine: git changes them.
    files = {file: (root / file).read_bytes().replace(b"\r\n", b"\n") for file in config["rules"]}
    return {**files, "params.json": json.dumps(params, indent=1, default=str).encode()}


def rules_version(name: str) -> str:
    """Short hash of the code and the parameters that decide the trades: it changes if any of them changes."""
    digest = hashlib.sha256()
    for file, content in _rule_files(name).items():
        digest.update(file.encode() + b"\0" + hashlib.sha256(content).digest())
    return digest.hexdigest()[:12]


# ------------------------------------------------------------------ write once
def _write_folder(name: str, folder: str, write_files, info: dict) -> Path:
    """Write a folder aside, seal it, then give it its name: it is either complete or not there."""
    root = log_root(name)
    root.mkdir(parents=True, exist_ok=True)
    target = root / folder
    if target.exists():
        raise FileExistsError(f"{target} is already in the log: a sealed day is never written again.")
    chain = ([root / START] if (root / START).exists() else []) + day_folders(name)
    previous = {"folder": chain[-1].name, "seal_sha256": _sha(chain[-1] / SEAL)} if chain else None

    aside = Path(tempfile.mkdtemp(prefix=".writing_", dir=root))
    try:
        write_files(aside)
        files = {p.relative_to(aside).as_posix(): _sha(p) for p in sorted(aside.rglob("*")) if p.is_file()}
        seal = {"book": name, "folder": folder, **info, "previous": previous, "files": files}
        (aside / SEAL).write_text(json.dumps(seal, indent=1), encoding="utf-8", newline="\n")
        os.rename(aside, target)
    finally:
        if aside.exists():                     # only our own unfinished folder
            shutil.rmtree(aside, ignore_errors=True)
    for path in target.rglob("*"):
        if path.is_file():
            path.chmod(0o444)                  # read-only: against mistakes, the proof is the seal
    return target


def verify_log(name: str) -> list[str]:
    """Problems found in the log, [] when every seal is intact."""
    root, problems, previous = log_root(name), [], None
    chain = day_folders(name)
    if not (root / START).exists():
        return [f"{START} is missing"] if chain else []
    for folder in [root / START] + chain:
        path = folder / SEAL
        if not path.exists():
            problems.append(f"{folder.name}: {SEAL} is missing")
            previous = None
            continue
        seal = json.loads(path.read_text(encoding="utf-8"))
        for file, digest in seal["files"].items():
            if not (folder / file).exists():
                problems.append(f"{folder.name}: {file} is missing")
            elif _sha(folder / file) != digest:
                problems.append(f"{folder.name}: {file} was changed after it was sealed")
        if seal["folder"] != folder.name:
            problems.append(f"{folder.name}: the seal belongs to {seal['folder']}")
        expected = {"folder": previous.name, "seal_sha256": _sha(previous / SEAL)} if previous else None
        if folder.name != START and seal["previous"] != expected:
            problems.append(f"{folder.name}: the chain with the day before is broken")
        proof = folder / PROOF
        if proof.exists() and bytes.fromhex(_sha(path)) not in proof.read_bytes():
            problems.append(f"{folder.name}: {PROOF} belongs to a different seal")
        previous = folder
    return problems


# ------------------------------------------------------------------ prices
def last_settle(source: str = "live") -> pd.Timestamp:
    """Last day present in every price file the book needs: fixed and adjusted prices, VaR, spreads."""
    layers = [("fixed", "outright"), ("radj", "outright")] + [(f"var/var{w}", "outright") for w in (30, 60, 90)]
    needed = [(t, *layer) for t in TICKERS for layer in layers]
    needed += [(t, layer, "ts112") for t in ("CL", "B") for layer in ("radj", "var/var60")]
    return min(load_px(t, source, layer, dataset)["_date"].max() for t, layer, dataset in needed)


def _new_prices(name: str, mkt: Market, day: pd.Timestamp, source: str) -> pd.DataFrame:
    """Settles of `day`, plus recent ones that changed since they were written in the log.

    Example: 22-12 stored at 88.22 and later revised to 88.25 -> one more row, valuedate 22-12-2026, settle 88.25.
    """
    rows = mkt.fixed_rows
    rows = rows[(rows["_date"] <= day) & (rows["_date"] > day - pd.Timedelta(days=REVISION_DAYS))]
    rows = rows[["_date", "ticker", "matkey", "mseries", "value"]].rename(columns={"value": "settle"})

    history = pd.read_parquet(log_root(name) / START / "history.parquet")
    seen = [history] + [pd.read_csv(f / "prices.csv", dtype={"matkey": str}) for f in day_folders(name)[-REVISION_DAYS:]]
    seen = pd.concat(seen, ignore_index=True)
    seen["_date"] = _date(seen["valuedate"])
    seen = seen.drop_duplicates(["_date", "ticker", "matkey"], keep="last")
    rows = rows.merge(seen[["_date", "ticker", "matkey", "settle"]], on=["_date", "ticker", "matkey"], how="left",
                      suffixes=("", "_seen"))
    rows = rows[(rows["settle"] - rows["settle_seen"]).abs().fillna(1) > 1e-9]

    status = []
    for ticker in TICKERS:
        path = get_px_root(ticker, source) / "fixed" / "raw.parquet"
        if path.exists():
            raw = pd.read_parquet(path, columns=["date", "month", "year", "status"])
            status.append(pd.DataFrame({
                "_date": pd.to_datetime(raw["date"]).dt.normalize().astype("datetime64[ns]"), "ticker": ticker,
                "matkey": raw["month"].astype(int).map("{:02d}".format) + raw["year"].astype(int).astype(str),
                "status": raw["status"].str.lower()}))
    if status:
        rows = rows.astype({"_date": "datetime64[ns]"}).merge(
            pd.concat(status).drop_duplicates(["_date", "ticker", "matkey"], keep="last"),
            on=["_date", "ticker", "matkey"], how="left")
    else:
        rows["status"] = ""
    rows["valuedate"] = rows["_date"].dt.strftime(DATE_FORMAT)
    return rows.sort_values(["_date", "ticker", "mseries"])[PRICE_COLUMNS].reset_index(drop=True)


# ------------------------------------------------------------------ runner
def _now() -> datetime:
    return datetime.now().astimezone()


def freeze_start(name: str, cfg: dict, source: str = "live") -> Path:
    """Seal a copy of the rules and of every settle up to now, before the book takes its first decision."""
    history = pd.concat([load_px(t, source, "fixed", "outright").assign(ticker=t) for t in TICKERS])
    history = history.sort_values(["_date", "ticker", "mseries"]).rename(columns={"value": "settle"})
    # Settles from the first live day on go in the prices.csv of their day.
    history = history[history["_date"] < _date(cfg["start"])][["valuedate", "ticker", "matkey", "mseries", "settle"]]

    def write(folder: Path):
        for file, content in _rule_files(name).items():
            path = folder / "rules" / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        save_formatted_parquet(history.reset_index(drop=True), folder / "history.parquet", list(history.columns))
        start = {"live_book": cfg, "rules_version": rules_version(name), "source": source,
                 "last_settle": history["valuedate"].iloc[-1], "python": sys.version.split()[0],
                 "pandas": pd.__version__}
        (folder / "start.json").write_text(json.dumps(start, indent=1), encoding="utf-8", newline="\n")

    path = _write_folder(name, START, write, {"sealed_at": _now().isoformat(timespec="seconds")})
    print(f"{name}: rules {rules_version(name)} and prices up to {history['valuedate'].iloc[-1]} sealed in {START}")
    return path


def _as_json(value):
    """numpy numbers -> plain Python numbers."""
    return value.item() if hasattr(value, "item") else str(value)


def _write_day(name: str, out: dict, prices: pd.DataFrame, day: pd.Timestamp) -> Path:
    now = _now()
    status = prices.loc[prices["valuedate"] == day.strftime(DATE_FORMAT), "status"]
    book = {**out["book"], "price_status": "/".join(sorted(set(status.dropna()) - {""})),
            "calculated_at": now.isoformat(timespec="seconds"), "days_late": (now.date() - day.date()).days,
            "rules_version": rules_version(name)}

    def write(folder: Path):
        tables = {"trades": out["trades"], "positions": out["positions"], "orders": out["orders"],
                  "book": pd.DataFrame([book]), "prices": prices}
        for file, table in tables.items():
            table.to_csv(folder / f"{file}.csv", index=False, float_format="%.10g", lineterminator="\n",
                         encoding="utf-8")
        (folder / "state.json").write_text(json.dumps(out["state"], indent=1, default=_as_json), encoding="utf-8",
                                           newline="\n")

    return _write_folder(name, day.strftime("%Y-%m-%d"), write, {"sealed_at": book["calculated_at"]})


def run_live_book(name: str = "mini_v1", source: str = "live") -> list[str]:
    """Bring one live book up to date: every settle not in the log yet, oldest first. Returns the days written."""
    cfg = load_live_config()["live_books"][name]
    start, end = _date(cfg["start"]), _date(cfg["end"]) if cfg.get("end") else None

    problems = verify_log(name)
    if problems:
        raise RuntimeError(f"{name}: the log does not match its seals, nothing written.\n  " + "\n  ".join(problems))

    root, done = log_root(name), day_folders(name)
    if not (root / START).exists():
        if pd.Timestamp(_now().date()) < _date(cfg["freeze_on"]):
            print(f"{name}: starts on {cfg['start']}, rules sealed from {cfg['freeze_on']}.")
            return []
        freeze_start(name, cfg, source)
    frozen = json.loads((root / START / "start.json").read_text(encoding="utf-8"))["rules_version"]
    if rules_version(name) != frozen:
        print(f"  ! {name}: rules {rules_version(name)} are not the ones sealed at the start ({frozen}). "
              "Days written from now on carry the new version.")

    since = pd.Timestamp(done[-1].name) if done else start - pd.Timedelta(days=1)
    until = last_settle(source)
    if end is not None:
        until = min(until, end)
    if until <= since or until < start:
        print(f"{name}: no new settle (last one in the log: {done[-1].name if done else 'none'}).")
        return []

    mkt = Market(cfg["book"], cfg["variant"], source, until)
    # Missed days (PC off) are calculated in order, each one only with the settles up to that day.
    days = [d for d in mkt.cal if since < d <= until]
    state = json.loads((done[-1] / "state.json").read_text(encoding="utf-8")) if done else empty_state()
    for day in days:
        out = process_day(mkt, state, day, cfg)
        _write_day(name, out, _new_prices(name, mkt, day, source), day)
        state, b = out["state"], out["book"]
        print(f"{name} {day:%d-%m-%Y}: {len(out['trades'])} trade rows, {b['n_positions']} open, "
              f"{b['n_orders']} orders for the next settle, net {b['net_pnl']:,.0f}, total {b['cum_pnl']:,.0f}, "
              f"VaR {b['var95']:,.0f}, {b['status']}")
        if b["status"] != "OK":
            print(f"  ! drawdown {b['drawdown']:,.0f}: {b['status']}")
    return [d.strftime("%Y-%m-%d") for d in days]


# ------------------------------------------------------------------ proof of time
def stamp_log(name: str, calendars: list[str] | None = None) -> None:
    """Ask the calendars for the proof of every seal without one, and complete the ones waiting for Bitcoin.

    Only the hash of seal.json leaves the PC. Without internet it is done at the next run.
    """
    from opentimestamps.calendar import RemoteCalendar
    from opentimestamps.core.notary import BitcoinBlockHeaderAttestation, PendingAttestation
    from opentimestamps.core.op import OpAppend, OpSHA256
    from opentimestamps.core.serialize import BytesDeserializationContext, BytesSerializationContext
    from opentimestamps.core.timestamp import DetachedTimestampFile, Timestamp

    def save(proof, path: Path):
        ctx = BytesSerializationContext()
        proof.serialize(ctx)
        aside = path.with_name(PROOF + ".tmp")
        aside.write_bytes(ctx.getbytes())
        os.replace(aside, path)

    calendars = calendars or load_live_config()["timestamp_calendars"]
    root, count = log_root(name), {"new": 0, "completed": 0, "waiting": 0, "failed": 0}
    folders = ([root / START] if (root / START).exists() else []) + day_folders(name)
    for folder in folders:
        path = folder / PROOF
        if not path.exists():
            stamp = Timestamp(bytes.fromhex(_sha(folder / SEAL)))
            leaf = stamp.ops.add(OpAppend(os.urandom(16))).ops.add(OpSHA256())   # the calendar sees a blinded hash
            answers = 0
            for url in calendars:
                try:
                    leaf.merge(RemoteCalendar(url).submit(leaf.msg, timeout=15))
                    answers += 1
                except Exception as exc:                 # one calendar down is fine
                    print(f"  {folder.name}: {url} did not answer ({type(exc).__name__}: {exc})")
            if answers:
                save(DetachedTimestampFile(OpSHA256(), stamp), path)
            count["new" if answers else "failed"] += 1
            continue

        proof = DetachedTimestampFile.deserialize(BytesDeserializationContext(path.read_bytes()))
        notaries = [a for _, a in proof.timestamp.all_attestations()]
        if any(isinstance(a, BitcoinBlockHeaderAttestation) for a in notaries):
            continue
        for node in list(_nodes(proof.timestamp)):
            for note in [a for a in node.attestations if isinstance(a, PendingAttestation)]:
                try:
                    node.merge(RemoteCalendar(note.uri).get_timestamp(node.msg, timeout=15))
                except Exception:                        # not in a block yet: next run
                    pass
        if any(isinstance(a, BitcoinBlockHeaderAttestation) for _, a in proof.timestamp.all_attestations()):
            save(proof, path)
            count["completed"] += 1
        else:
            count["waiting"] += 1
    print(f"{name} proofs of time: {count['new']} new, {count['completed']} now on Bitcoin, "
          f"{count['waiting']} waiting for a block, {count['failed']} to retry")


def _nodes(stamp):
    yield stamp
    for child in stamp.ops.values():
        yield from _nodes(child)


def proof_status(folder: Path) -> str:
    """'missing', 'waiting' (sent, not in a block yet) or 'bitcoin'. 0588960d73d71901 marks a Bitcoin block."""
    path = folder / PROOF
    if not path.exists():
        return "missing"
    return "bitcoin" if bytes.fromhex("0588960d73d71901") in path.read_bytes() else "waiting"


# ------------------------------------------------------------------ reading
def read_log(name: str, table: str) -> pd.DataFrame:
    """One table for the whole life of the book: trades, positions, orders, book or prices, with the day in `day`."""
    parts = []
    for folder in day_folders(name):
        data = pd.read_csv(folder / f"{table}.csv", dtype={"matkey": str, "signal_date": str})
        if len(data):
            parts.append(data.assign(day=pd.Timestamp(folder.name)))
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
