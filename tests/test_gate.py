import datetime as dt, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import schedule_gate as g

CT = g.CT
def at(y, m, d, h, mi=5): return dt.datetime(y, m, d, h, mi, tzinfo=CT)
def leagues(*a, **k): return [e["league"] for e in g.decide(*a, **k)[0]]


class Gate(unittest.TestCase):
    def test_a_late_scheduled_run_still_updates(self):
        for hour in range(24):    # GitHub can start a run many hours late: the time of day must not matter
            self.assertEqual(leagues("schedule", now=at(2026, 12, 13, hour)), ["nba", "nfl", "cfb", "cbb"], hour)

    def test_season_windows(self):
        self.assertEqual(leagues("schedule", now=at(2026, 12, 21, 9)), ["nba", "nfl", "cfb", "cbb"])      # college basketball has no start date any more
        self.assertEqual(leagues("schedule", now=at(2027, 1, 15, 9)), ["nba", "cfb", "cbb"])
        self.assertEqual(leagues("schedule", now=at(2027, 3, 15, 9)), ["nba"])
        self.assertEqual(leagues("schedule", now=at(2027, 4, 20, 9)), [])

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
