"""Offline forecasting and crash-safe admission. No network calls or purchases."""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Iterable, Mapping

WINDOWS = {"5h": 5 * 3600, "day": 86400, "week": 7 * 86400, "30d": 30 * 86400}
PROVIDERS = ("flow", "gemini")
SOURCES = {
    "flow": "https://support.google.com/flow/answer/16526234?hl=en",
    "gemini": "https://support.google.com/gemini/answer/16275805?hl=en",
}


def _integer(name: str, value: int, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def flow_cost(seconds: int, resolution: str = "720p") -> int:
    """Omni Flash 1.2, one fresh generation, subscriber, one output (not extend)."""
    rates = {"360p": 1, "720p": 3}
    if _integer("seconds", seconds, 1) > 15 or resolution not in rates:
        raise ValueError("use 1–15 whole seconds and 360p or 720p")
    return rates[resolution] * (seconds + max(0, seconds - 10))


def _pace(episodes: float) -> dict:
    return {key: round(episodes * seconds / WINDOWS["30d"], 3)
            for key, seconds in WINDOWS.items()}


def estimate(shots: Iterable[int] = (10, 10, 10), *, balance: int,
             monthly: int, resolution: str = "720p", reserve: int = 0) -> dict:
    """Scenario inputs, never a balance lookup. Never add the current snapshot to a plan."""
    for name, value in (("balance", balance), ("monthly", monthly), ("reserve", reserve)):
        _integer(name, value)
    costs = [flow_cost(sec, resolution) for sec in shots]
    if not costs:
        raise ValueError("at least one shot is required")
    cost = sum(costs)
    spendable = max(0, balance - reserve)
    # Model separate pools, no rollover or split payment. Carry unfinished edits
    # across days; use the monthly pool after the 30 daily batches. Not optimal
    # for unequal shots, deliberately: a reproducible, feasible example.
    completed = 0
    for pool in [50] * 30 + [monthly % cost]:
        while pool >= costs[completed % len(costs)]:
            pool -= costs[completed % len(costs)]
            completed += 1
    separate = monthly // cost + completed // len(costs)
    return {
        "resolution": resolution, "shot_credits": costs, "episode_credits": cost,
        "balance_input": balance, "keep_in_balance": reserve, "spendable": spendable,
        "episodes_now": spendable // cost,
        "episodes_now_one_longest_retake_each": spendable // (cost + max(costs)),
        "monthly_input": monthly, "episodes_monthly_only": monthly // cost,
        "monthly_only_episode_pace": _pace(monthly / cost),
        "daily_scenario_credits": 50,
        "episodes_if_separate_daily_used_all_30_days": separate,
        "separate_daily_episode_pace": _pace(separate),
        "pooled_arithmetic_ceiling_only": (monthly + 30 * 50) // cost,
        "gemini_episode_pace": None, "sources": SOURCES,
    }


def gemini_estimate(*, calls: int, used_5h_pct: int, used_week_pct: int,
                    shots_per_episode: int = 3) -> dict:
    """Extrapolate an isolated sample's percentage-point deltas, not fixed quotas."""
    _integer("calls", calls, 1)
    _integer("shots_per_episode", shots_per_episode, 1)
    for name, value in (("used_5h_pct", used_5h_pct), ("used_week_pct", used_week_pct)):
        if _integer(name, value, 1) > 100:
            raise ValueError("use positive percentage point deltas up to 100")
    burst = calls * 100 // used_5h_pct
    week = calls * 100 // used_week_pct
    # Compare both windows in the same units. An isolated five-hour burst
    # is not sustainable if it consumes a disproportionately large weekly share.
    pace = min(burst * 24 / 5, week / 7) / shots_per_episode
    return {"sample_calls": calls, "estimated_burst_calls": min(burst, week),
            "estimated_sustained_episode_pace": _pace(pace * 30)}


def route_provider(*, flow_available: bool, gemini_available: bool,
                   prefer: str = "flow") -> str | None:
    """Choose among verified, authorized, compatible providers. Unknown => wait."""
    if prefer not in PROVIDERS:
        raise ValueError("unsupported provider")
    available = {"flow": flow_available, "gemini": gemini_available}
    return next((p for p in (prefer, *PROVIDERS) if available[p] is True), None)


class BudgetBlocked(RuntimeError):
    """No admission: do not submit, switch providers or retry blindly."""


class QuotaLedger:
    """One persistent SQLite file per account, shared by all local workers.

    A successful reserve returns the only permission to submit that attempt.
    A crash leaves a durable hold until a known outcome is reconciled.
    """

    def __init__(self, path: str | Path):
        if not str(path).strip() or str(path) == ":memory:":
            raise ValueError("a persistent local path is required")
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._tx() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS charges (
                job TEXT NOT NULL, attempt INTEGER NOT NULL, provider TEXT NOT NULL,
                quoted INTEGER NOT NULL, reserved INTEGER NOT NULL, state TEXT NOT NULL,
                actual INTEGER, settled INTEGER, PRIMARY KEY (job, attempt))""")

    @contextmanager
    def _tx(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _latest(db, job):
        return db.execute("SELECT * FROM charges WHERE job=? ORDER BY attempt DESC LIMIT 1",
                          (job,)).fetchone()

    def status(self, job: str) -> dict | None:
        with self._tx() as db:
            row = self._latest(db, job)
            return dict(row) if row else None

    def reserve(self, job: str, *, provider: str, quote: int, available: int,
                observed_at: int, caps: Mapping[str, int], authorized: bool = False,
                reserve: int = 0, max_attempts: int = 1) -> int:
        """Use a fresh UI quote and balance. Units: Flow credits or Gemini call slots."""
        if authorized is not True:
            raise BudgetBlocked("explicit authorization required")
        if not isinstance(job, str) or not job.strip() or job != job.strip():
            raise ValueError("stable, nonempty shot key required")
        if provider not in PROVIDERS or (provider == "gemini" and quote != 1):
            raise ValueError("use flow credits or one included gemini call")
        _integer("quote", quote, 1)
        _integer("available", available)
        _integer("observed_at", observed_at)
        _integer("reserve", reserve)
        _integer("max_attempts", max_attempts, 1)
        if set(caps) != set(WINDOWS):
            raise ValueError(f"set all rolling caps: {list(WINDOWS)}")
        limits = {window: _integer(window, caps[window]) for window in WINDOWS}
        with self._tx() as db:
            now = int(time.time())
            if not 0 <= now - observed_at <= 300:
                raise BudgetBlocked("refresh balance and provider availability")
            prior = self._latest(db, job)
            if prior and prior["state"] != "retryable":
                raise BudgetBlocked(f"already {prior['state']}: reconcile or reuse")
            attempt = prior["attempt"] + 1 if prior else 1
            if attempt > max_attempts:
                raise BudgetBlocked("attempt limit")

            def used_since(start):
                # Pending charges count even across resets. Reconciliations at the
                # exact snapshot second count too: a conservative race tie-break.
                return db.execute("""SELECT COALESCE(SUM(COALESCE(actual, quoted)), 0)
                    FROM charges WHERE provider=? AND (settled IS NULL OR settled >= ?)""",
                                  (provider, start)).fetchone()[0]

            if quote + reserve + used_since(observed_at) > available:
                raise BudgetBlocked("insufficient unreserved balance")
            for window, seconds in WINDOWS.items():
                if quote + used_since(now - seconds + 1) > limits[window]:
                    raise BudgetBlocked(f"{window} cap")
            db.execute("INSERT INTO charges VALUES (?,?,?,?,?,'held',NULL,NULL)",
                       (job, attempt, provider, quote, now))
            return attempt

    def reconcile(self, job: str, attempt: int, *, outcome: str, actual: int) -> None:
        """Settle verified results only. Unknown results remain held, including timeouts."""
        if outcome not in ("done", "retryable"):
            raise ValueError("only verified success or confirmed failure may settle")
        _integer("actual", actual)
        _integer("attempt", attempt, 1)
        with self._tx() as db:
            row = db.execute("SELECT * FROM charges WHERE job=? AND attempt=?",
                             (job, attempt)).fetchone()
            if not row:
                raise BudgetBlocked("unknown attempt")
            if row["state"] == outcome and row["actual"] == actual:
                return
            if row["state"] != "held":
                raise BudgetBlocked("already settled")
            db.execute("UPDATE charges SET state=?, actual=?, settled=? WHERE job=? AND attempt=?",
                       (outcome, actual, int(time.time()), job, attempt))


def main() -> None:
    parser = argparse.ArgumentParser(description="Flow planning only. Inputs are not live balances.")
    parser.add_argument("--shots", type=int, nargs="+", default=[10, 10, 10])
    parser.add_argument("--resolution", choices=("360p", "720p"), default="720p")
    parser.add_argument("--balance", type=int, required=True)
    parser.add_argument("--monthly", type=int, required=True)
    parser.add_argument("--reserve", type=int, default=0)
    try:
        print(json.dumps(estimate(**vars(parser.parse_args())), indent=2))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
