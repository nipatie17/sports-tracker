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
        self.assertEqual(leagues("schedule", "0 12 * * *", now=at(2026, 12, 11, 7, 50)), ["nba"])      # a late start still counts

    def test_every_league_runs_every_day_of_its_window(self):
        for d in range(7):    # no slate gate and no day-of-week limits any more
            day = dt.date(2026, 12, 14) + dt.timedelta(days=d)
            self.assertEqual(leagues("schedule", "30 12 * * *", now=at(day.year, day.month, day.day, 6)), ["nfl"], day)
            self.assertEqual(leagues("schedule", "45 12 * * *", now=at(day.year, day.month, day.day, 6, 50)), ["cfb"], day)

    def test_windows(self):
        self.assertEqual(leagues("schedule", "30 12 * * *", now=at(2027, 1, 15, 6)), [])               # after Jan 12
        self.assertEqual(leagues("schedule", "15 12 * * *", now=at(2026, 12, 20, 6)), [])              # cbb before Dec 28
        self.assertEqual(leagues("schedule", "15 12 * * *", now=at(2026, 12, 28, 6)), ["cbb"])
        self.assertEqual(leagues("schedule", "15 12 * * *", now=at(2027, 3, 15, 6)), [])
        self.assertEqual(leagues("schedule", "0 12 * * *", now=at(2027, 4, 20, 6)), [])
        self.assertEqual(leagues("schedule", "45 12 * * *", now=at(2027, 2, 1, 6, 50)), [])            # cfb after Jan 31

    def test_nba_injury_slots(self):
        # winter: 18:30 UTC = 12:30 PM, 21:15 UTC = 3:15 PM, 01:15 UTC = 7:15 PM (previous Chicago day)
        self.assertEqual(leagues("schedule", "30 18 * * *", now=at(2026, 12, 11, 12, 35)), ["nba"])
        self.assertEqual(leagues("schedule", "30 17 * * *", now=at(2026, 12, 11, 11, 35)), [])
        self.assertEqual(leagues("schedule", "15 21 * * *", now=at(2026, 12, 11, 15, 20)), ["nba"])
        self.assertEqual(leagues("schedule", "15 20 * * *", now=at(2026, 12, 11, 14, 20)), [])
        self.assertEqual(leagues("schedule", "15 1 * * *", now=at(2026, 12, 11, 19, 20)), ["nba"])
        self.assertEqual(leagues("schedule", "15 0 * * *", now=at(2026, 12, 11, 18, 20)), [])

    def test_workflow_crons_match_slots(self):
        text = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "update.yml").read_text(encoding="utf-8")
        import re
        crons = set(re.findall(r'cron: "(\d+) (\d+) \* \* \*"', text))
        want = {(str(m), str(h)) for s in g.SLOTS for m, h in s["crons"]}
        self.assertEqual(crons, want)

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
