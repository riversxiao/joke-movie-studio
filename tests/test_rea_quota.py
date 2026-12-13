"""All quota tests are offline. No bearer tokens, Google sessions or external processes."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from rea_workflow.quota import (
    WINDOWS, BudgetBlocked, QuotaLedger, estimate, flow_cost, gemini_estimate, route_provider,
)


class ForecastTests(unittest.TestCase):
    def test_marginal_cost_not_double_whole_clip(self):
        self.assertEqual([flow_cost(t) for t in (1, 9, 10, 11, 15)], [3, 27, 30, 36, 60])
        self.assertEqual(flow_cost(15, "360p"), 20)
        self.assertEqual(flow_cost(9) + flow_cost(8), 51)
        self.assertEqual(flow_cost(13) + flow_cost(4), 60)

    def test_do_not_count_renewal_or_gemini_against_today(self):
        report = estimate(balance=935, monthly=1000, reserve=5)
        self.assertEqual(report["shot_credits"], [30] * 3)
        self.assertEqual(report["episode_credits"], 90)
        self.assertEqual(report["episodes_now"], 10)
        self.assertEqual(report["episodes_now_one_longest_retake_each"], 7)
        self.assertEqual(report["episodes_monthly_only"], 11)
        self.assertEqual(report["episodes_if_separate_daily_used_all_30_days"], 21)
        self.assertEqual(report["pooled_arithmetic_ceiling_only"], 27)
        self.assertEqual(report["separate_daily_episode_pace"]["week"], 4.9)
        self.assertIsNone(report["gemini_episode_pace"])

    def test_pools_and_resolution(self):
        report = estimate(balance=15, reserve=16, monthly=1000, resolution="360p")
        self.assertEqual(report["episodes_now"], 0)
        self.assertEqual(report["episodes_if_separate_daily_used_all_30_days"], 83)
        self.assertEqual(report["episode_credits"], 30)
        # A 60-credit shot cannot be bought with 50 expiring daily credits alone.
        report = estimate([15], balance=0, monthly=0)
        self.assertEqual(report["episodes_if_separate_daily_used_all_30_days"], 0)

    def test_invalid_costs(self):
        for seconds in (True, 0, 3.5, -1, 16, "10"):
            with self.assertRaises(ValueError):
                flow_cost(seconds)
        with self.assertRaises(ValueError):
            flow_cost(10, "4k")
        for bad in ({"shots": []}, {"reserve": -1}, {"monthly": -2}):
            with self.assertRaises(ValueError):
                estimate(**dict({"balance": 10, "monthly": 100}, **bad))

    def test_gemini_uses_both_windows_not_a_fixed_quota(self):
        example = gemini_estimate(calls=3, used_5h_pct=50, used_week_pct=10)
        self.assertEqual(example["estimated_burst_calls"], 6)
        self.assertEqual(example["estimated_sustained_episode_pace"]["week"], 10.0)
        with self.assertRaises(ValueError):
            gemini_estimate(calls=1, used_5h_pct=10, used_week_pct=0)

    def test_provider_unknown_waits(self):
        self.assertEqual(route_provider(flow_available=True, gemini_available=True), "flow")
        self.assertEqual(route_provider(flow_available=True, gemini_available=True,
                                        prefer="gemini"), "gemini")
        self.assertEqual(route_provider(flow_available=False, gemini_available=True), "gemini")
        self.assertIsNone(route_provider(flow_available=None, gemini_available="unknown"))
        with self.assertRaises(ValueError):
            route_provider(flow_available=True, gemini_available=False, prefer="external")


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "charges.sqlite3"
        self.store = QuotaLedger(self.path)
        timer = patch("rea_workflow.quota.time.time", return_value=1_800_000_000)
        self.now = timer.start()
        self.addCleanup(timer.stop)

    def submit(self, job="episode/01", ledger=None, **overrides):
        args = dict(provider="flow", quote=30, available=100, observed_at=self.now(),
                    caps=dict.fromkeys(WINDOWS, 120), authorized=True)
        args.update(overrides)
        return (ledger or self.store).reserve(job, **args)

    def test_requires_authority_and_fresh_snapshot(self):
        for change in (dict(authorized=False), dict(authorized=1),
                       dict(observed_at=self.now() - 301), dict(observed_at=self.now() + 1),
                       dict(available=29), dict(available=40, reserve=11)):
            with self.assertRaises(BudgetBlocked):
                self.submit(**change)
        self.assertIsNone(self.store.status("episode/01"))

    def test_reject_unbounded_inputs(self):
        for change in (dict(caps={}), dict(quote=0), dict(available=True),
                       dict(max_attempts=-1), dict(provider="other"),
                       dict(provider="gemini", quote=30)):
            with self.assertRaises(ValueError):
                self.submit(**change)
        with self.assertRaises(ValueError):
            QuotaLedger(":memory:")

    def test_restart_does_not_replay_or_release_unknown_charge(self):
        self.assertEqual(self.submit(), 1)
        restarted = QuotaLedger(self.path)
        self.now.return_value += 40 * 86400
        self.assertEqual(restarted.status("episode/01")["state"], "held")
        with self.assertRaises(BudgetBlocked):
            self.submit(ledger=restarted, max_attempts=2, provider="gemini", quote=1)
        with self.assertRaises(BudgetBlocked):
            self.submit("episode/02", ledger=restarted, available=59)
        with self.assertRaises(ValueError):
            restarted.reconcile("episode/01", 1, outcome="timeout", actual=0)

    def test_verified_retry_and_idempotent_success(self):
        self.submit()
        self.store.reconcile("episode/01", 1, outcome="retryable", actual=0)
        with self.assertRaises(BudgetBlocked):
            self.submit()
        self.assertEqual(self.submit(max_attempts=2), 2)
        for _ in range(2):
            self.store.reconcile("episode/01", 2, outcome="done", actual=30)
        with self.assertRaises(BudgetBlocked):
            self.store.reconcile("episode/01", 2, outcome="retryable", actual=0)
        with self.assertRaises(BudgetBlocked):
            self.submit(max_attempts=10)
        with self.assertRaises(BudgetBlocked):
            self.store.reconcile("episode/01", 3, outcome="done", actual=10)

    def test_all_rolling_limits_include_real_cost_even_on_failure(self):
        for window, duration in WINDOWS.items():
            with self.subTest(window=window):
                ledger = QuotaLedger(self.path.with_name(window + ".db"))
                self.submit(ledger=ledger)
                ledger.reconcile("episode/01", 1, outcome="retryable", actual=35)
                caps = dict.fromkeys(WINDOWS, 120)
                caps[window] = 64
                self.now.return_value += duration - 1
                with self.assertRaisesRegex(BudgetBlocked, window):
                    self.submit("episode/02", ledger=ledger, caps=caps)
                self.now.return_value += 1
                self.assertEqual(self.submit("episode/02", ledger=ledger, caps=caps), 1)

    def test_snapshot_double_spend_and_provider_isolation(self):
        stamp = self.now()
        self.submit(available=30)
        self.store.reconcile("episode/01", 1, outcome="done", actual=30)
        self.now.return_value += 1
        with self.assertRaises(BudgetBlocked):
            self.submit("episode/02", observed_at=stamp, available=30)
        self.assertEqual(self.submit("episode/02", available=30), 1)
        self.assertEqual(self.submit("episode/03", provider="gemini", quote=1, available=1), 1)

    def test_parallel_workers_share_one_last_slot(self):
        def reserve(index):
            try:
                return self.submit(f"episode/{index}", available=30)
            except BudgetBlocked:
                return 0

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(reserve, range(12))), 1)


if __name__ == "__main__":
    unittest.main()
