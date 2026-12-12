import datetime as dt, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import schedule_gate as g

CT = g.CT
def at(y, m, d, h, mi=5): return dt.datetime(y, m, d, h, mi, tzinfo=CT)
def leagues(*a, **k): return [e["league"] for e in g.decide(*a, **k)[0]]


class Gate(unittest.TestCase):
    def test_winter_slot_runs_summer_slot_skips_in_winter(self):
        # 2026-12-11 is a Friday, Chicago is on CST: 12 UTC = 6 AM, 11 UTC = 5 AM
        self.assertEqual(leagues("schedule", "0 12 * * *", now=at(2026, 12, 11, 6)), ["nba"])
        self.assertEqual(leagues("schedule", "0 11 * * *", now=at(2026, 12, 11, 5)), [])

    def test_days_and_windows(self):
        self.assertEqual(leagues("schedule", "30 12 * * 0,1,2,5", now=at(2026, 12, 11, 6)), ["nfl"])      # Friday
        self.assertEqual(leagues("schedule", "30 12 * * 0,1,2,5", now=at(2026, 12, 10, 6)), [])          # Thursday
        self.assertEqual(leagues("schedule", "30 12 * * 0,1,2,5", now=at(2027, 1, 15, 6)), [])           # after Jan 12 (Friday)
        self.assertEqual(leagues("schedule", "45 12 * * 5,6", now=at(2026, 12, 12, 6, 50)), ["cfb"])     # Saturday
        self.assertEqual(leagues("schedule", "15 12 * * *", now=at(2026, 12, 20, 6)), [])                # before Dec 28
        self.assertEqual(leagues("schedule", "15 12 * * *", now=at(2026, 12, 28, 6)), ["cbb"])
        self.assertEqual(leagues("schedule", "15 12 * * *", now=at(2027, 3, 15, 6)), [])
        self.assertEqual(leagues("schedule", "0 12 * * *", now=at(2027, 4, 20, 6)), [])

    def test_every_league_sets_a_profile_name(self):    # an empty TRACKER_LEAGUE breaks the scripts (KeyError '')
        for e in g.decide("workflow_dispatch", league="all")[0]: self.assertIn(e["tracker_league"], ("nba", "nfl", "cfb", "cbb"))

    def test_manual_and_push(self):
        self.assertEqual(leagues("workflow_dispatch", league="all"), ["nba", "nfl", "cfb", "cbb"])
        self.assertEqual(leagues("workflow_dispatch", league="cfb"), ["cfb"])
        self.assertEqual(leagues("push"), [])
        e = g.decide("workflow_dispatch", league="cfb")[0][0]
        self.assertEqual((e["script"], e["tracker_league"], e["data"]), ("nfl_tracker/tracker.py", "cfb", "nfl_tracker/cfb/data"))


if __name__ == "__main__":
    unittest.main()
