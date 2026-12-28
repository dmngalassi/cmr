# Live book: how it works and how to check it

`mini_v1` is a paper-trading book run entirely by code. This page explains what it trades, how each day is recorded, and
how anyone can check that no trade was changed afterwards.

| | |
|---|---|
| Track record starts | 04-01-2027, empty book |
| Rules frozen until | 30-06-2027 |
| Warm-up | 28-12-2026 to 03-01-2027 (`mini_v1_warmup`). Tests the process, not part of the track record |
| Log | `data/paper/<book>/`, on the PC, with a copy in Google Sheets |
| Check | `python -m runners.run_live_book --verify` |

Nobody enters, sizes or closes a trade by hand. Money and fills are simulated: this is not a brokerage account.

## 1. What it trades

Ten lines from three strategies, on WTI (CL), Brent (B), heating oil (HO) and gasoline (RB).

| Strategy | Lines | Idea | Exit |
|---|---|---|---|
| Carry | HO and B, VaR on 30, 60 and 90 days | Second contract, on the side the curve pays. Only when carry divided by VaR is in the top or bottom quarter of its last 90 days | ±1.5 VaR, or the roll |
| Crack to curve | CL and B, M1-M12 spread | The 3-2-1 crack jumps over 5 days: refiners want prompt barrels, so buy the front against the back. Opposite when it falls | ±3 VaR, or 20 trading days |
| Curve momentum pair | one pair, two exits | Long the strongest market of the four over 3 months, short the weakest | ±$150k (fast) or ±$300k (swing) per $100k of VaR on each leg, or the first roll |

Strategy rules and backtests: `strategies/v1/reports/`. Book rules: `strategies/STRATEGIES.md`.

**Timing.** A signal computed on the settle of day *t* is filled at the settle of day *t+1*. This holds
even when the data reach the PC later.

**Fills.** Stops and targets are checked on settles and filled at their level. A stop also pays 0.05 $/bbl of slippage. Every
leg pays 1 tick per side.

**Risk limits**

| Limit | Value | What happens |
|---|---|---|
| Risk budget | $1M of 1-day VaR | Split between strategies, then between their lines. At most $200k per line |
| Book VaR | $700k | New entries are reduced, then open trades are trimmed |
| Worst past day | $4M | Today's positions are run through every past day. New entries are cut if the worst one costs more |
| Drawdown | $2.3M from the peak | Warning only |
| Drawdown | $4M from the peak | Everything is closed at the next settle and the book stops |

## 2. What happens every day

The PC runs a job at 10:00 Rome time, or as soon as it is switched on.

1. New settles are downloaded and checked.
2. For each new day, oldest first: exits, then the orders decided the day before, then the orders for the next settle.
3. The day is written in its own folder and sealed.
4. The seal is sent to public time-stamping servers.
5. The new files are copied to Google Sheets.

If the PC was off, the missed days are calculated in order, each one using only the settles up to that day.

## 3. What is recorded

```
data/paper/mini_v1/
    _start/            sealed before the first trade
        rules/         copy of the code and parameters that decide the trades
        history.parquet   every settle up to that point
        start.json, seal.json, seal.json.ots
    2027-01-04/        one folder per market day
        trades.csv     entries, exits, trims and their reason
        positions.csv  what is open after the settle, with stop and target
        orders.csv     what will be done at the next settle
        book.csv       P&L, drawdown, VaR, worst past day, time of calculation, version of the rules
        prices.csv     settles used that day
        state.json     exact numbers carried to the next day
        seal.json      fingerprints of the files above and of the previous seal
        seal.json.ots  proof of time
```

Example of a trade, with made-up numbers. Brent carry has a $60k budget and VaR is 4.00 $/bbl, so the size is
60,000 / (4.00 × 1,000) = 15 lots.

| Row in `trades.csv` | Price | P&L |
|---|---|---|
| ENTRY, 15 lots long. Stop 72.00, target 84.00 | 78.00 | |
| EXIT, reason TP. The settle was 84.50, the fill is the level | 84.00 | 6.00 × 15 × 1,000 = 90,000, minus 300 of costs = **89,700** |

**Corrections only go forward.** If the exchange revises a settle after it was used, the old day stays as it is. The
difference is booked as an `ADJUST` row on the next new day.

## 4. Why a change would show

A SHA-256 fingerprint is a code computed from a file. Change one digit in the file and the code is completely different.

```
2027-01-04              2027-01-05              2027-01-06
trades.csv, ...         trades.csv, ...         trades.csv, ...
      |                       |                       |
  seal.json  ---------->  seal.json  ---------->  seal.json
      |                       |                       |
 proof of time           proof of time           proof of time
```

| Someone tries to | What gives it away |
|---|---|
| Change a price, a lot or a P&L | The file no longer matches its fingerprint in `seal.json` |
| Change the file and its seal | The next day holds the fingerprint of the original seal |
| Rewrite every seal from that day on | The proofs of time belong to the original seals. New ones would carry a later date |
| Remove a day in the middle | The chain breaks |
| Remove the last days | The chain alone does **not** show it. The copy in Google Sheets does |
| Change the rules | `rules_version` changes in `book.csv` from that day on, and the original is in `_start/rules/` |

The proof of time comes from [OpenTimestamps](https://opentimestamps.org), a free public service that anchors fingerprints
in the Bitcoin blockchain. It shows that a seal existed at a given date, and nobody can backdate it, including the owner
of the log. Only a fingerprint leaves the PC, never prices or trades.

## 5. How to check it

**With this repository**

```
python -m runners.run_live_book --verify
```

It writes nothing. The expected answer is `mini_v1: N days, seals intact`. Otherwise it names the day and the file.

**Without trusting this code.** You only need the log folder and Python. Save this as `check_log.py` and run
`python check_log.py path/to/mini_v1`:

```python
import hashlib, json, sys
from pathlib import Path

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def check(root):
    previous, errors = None, 0
    folders = [root / "_start"] + sorted(p for p in root.glob("[0-9]*") if p.is_dir())
    for folder in folders:
        seal = json.loads((folder / "seal.json").read_text(encoding="utf-8"))
        wrong = [f for f, code in seal["files"].items() if not (folder / f).exists() or sha(folder / f) != code]
        if previous and seal["previous"]["seal_sha256"] != sha(previous / "seal.json"):
            wrong.append("chain with the day before")
        errors += len(wrong)
        print(folder.name, "OK" if not wrong else f"CHANGED: {wrong}")
        previous = folder
    print(f"{len(folders)} folders, {errors} problems. Last seal: {sha(previous / 'seal.json')}")

check(Path(sys.argv[1]))
```

**The date of a seal.** Open [opentimestamps.org](https://opentimestamps.org), drop `seal.json.ots` of any day and then its
`seal.json`. The site answers with the Bitcoin block and its date. A new proof stays pending until it is in a block, and is
completed by a later run of the daily job. The last seal is enough to date the whole chain before it.

**The copy in Google Sheets.** The tab `live_files` holds every file with its fingerprint, and rows are only added.
- `python -m utils.backup_live_book` compares the PC with the sheet. It stops if a file differs or is missing.
- `python -m utils.backup_live_book --restore` rebuilds the log in `restore/paper/`, without touching the original.

**One trade by hand.** Take a row of `trades.csv`, find its settles in the `prices.csv` of the entry and exit days, and redo
the calculation of section 3. The order must already be in `orders.csv` of the market day before the entry.

## 6. What this does not prove

- **That each decision came before its settle.** Settles usually arrive about two days late, so a day is often calculated
  after its fill price is known. `calculated_at` and `days_late` in `book.csv` show it openly. The protection is that rules
  and code are sealed before the start and leave no choice to make: the same rules on the same settles give the same trades.
- **That the fills were possible.** Settles are assumed to be tradable in full size. Highs and lows are not used, so a
  level touched during the day and lost before the settle is not seen.
- **That the settles are right.** They come from a data vendor. They can be compared with the exchange's published ones.
- **That this was the only book.** Someone could run many books and show the best one. This is why the fingerprint of the
  start is written here, in git, before the results exist.

## 7. Fingerprints of the start

SHA-256 of `_start/seal.json`. It covers the rules, the parameters and all the prices up to that point.

| Book | Sealed on | Rules version | Fingerprint |
|---|---|---|---|
| `mini_v1_warmup` | 28-12-2026, 18:39 Rome | `2f7b2f6109a4` | `11e4fa9258590220aeacc92cbe80f6f982327ca3d6cab3d5bbb5f6e9547e48dd` |
| `mini_v1` | to be added on 03-01-2027 | | |

## 8. Tests before going live

- Replayed from 2016 to 2026, the live code gives the same 1,610 trades as the backtest, with the same dates and exit
  reasons. P&L differs by 0.004%, from pair costs on whole lots and holidays when only Brent settles.
- Running day by day or catching up after days with the PC off gives identical files.
- Each attempt in the table of section 4 was tried on a copy of the log, with the result shown there (the
  Google Sheets one on a simulated sheet).

## 9. Where the code is

| File | Role |
|---|---|
| `config/live_book.yaml` | Start dates, drawdown limits, list of the files that count as rules |
| `config/book.yaml` | Lines, budgets, VaR and worst-day limits |
| `strategies/live_book.py` | One day of the book: exits, fills, new orders |
| `strategies/live_log.py` | Folders, seals, proofs of time, verification |
| `runners/run_live_book.py` | Daily run and `--verify` |
| `utils/backup_live_book.py` | Copy to Google Sheets and restore |
| `dashboard/pages/risk/live_book.py` | Dashboard page: Risk, Live Book |
