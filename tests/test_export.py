import csv, json, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import export_site_data as ex


def make_src(d, status="sheet_updated"):
    d = Path(d); d.mkdir(parents=True, exist_ok=True)
    (d / "a.csv").write_text("Name,Score,Name2\nx,1,\ny,2.5,N/A\n", encoding="utf-8")
    (d / "last_run.json").write_text(json.dumps({"status": status, "reason": "r", "meta": {}}))
    (d / "prop_data.json").write_text(json.dumps({"rows": [], "W": 10, "stamp": "s", "league": "nba"}))
    return d


class Enrich(unittest.TestCase):
    def test_stats_and_starts(self):
        pd = {"cats": [["Points", "pts", "PTS"], ["Assists", "ast", "AST"]], "rows": [
            {"id": "p42", "player": "A B", "team": "AAA", "avail": "", "blocks": [[10, 20], [1, 3]]},
            {"id": "p77", "player": "C D", "team": "BBB", "avail": "", "blocks": [[], []]}]}
        tables = {
            "players": (["player_id", "PPG", "P10", "P90", "APG", "AST P10", "AST P90"], [["42", 15.0, 8.0, 22.0, 2.0, 1.0, 3.0]]),
            "upcoming_players": (["Player", "Team", "Category", "Realistic Floor", "Realistic Ceiling"], [["A B", "AAA", "PTS", 9.5, 24.0]]),
            "player_game_log": (["Date", "Played", "Started", "player_id", "game_id"],
                                [["2026-12-0%d" % i, "True", str(i > 3), "42", "g%d" % i] for i in range(1, 8)] + [["2026-12-09", "False", "False", "42", "g9"]])}
        ex.enrich_prop("nba", pd, tables)
        a, b = pd["rows"]
        self.assertEqual(a["stats"][0], {"avg": 15.0, "lo": 9.5, "hi": 24.0, "kind": "realistic"})
        self.assertEqual(a["stats"][1], {"avg": 2.0, "lo": 1.0, "hi": 3.0, "kind": "p10p90"})
        self.assertEqual(a["start"], {"gp": 7, "gs": 4, "last5": [1, 1, 1, 1, 0]})      # newest first; the DNP game is not counted
        self.assertEqual(b["stats"][0], {"avg": None, "lo": None, "hi": None, "kind": ""})
        self.assertNotIn("start", b)

    def test_nfl_depth(self):
        pd = {"cats": [["Receiving", "r", "Rec"]], "rows": [
            {"id": "p9", "player": "W R", "team": "CIN", "avail": "", "blocks": [[50]]},
            {"id": "p8", "player": "B U", "team": "CIN", "avail": "", "blocks": [[5]]},
            {"id": "p7", "player": "X Y", "team": "ZZZ", "avail": "", "blocks": [[5]]}]}
        depth = {"teams": ["CIN"], "players": {"9": {"pos": "WR1", "starter": True, "team": "CIN"}}}
        ex.enrich_prop("nfl", pd, {"receiving": (["player_id", "Rec Yds/G", "P10", "P90"], [["9", 60.0, 20.0, 100.0]])}, depth)
        self.assertEqual(pd["rows"][0]["start"], {"depth": "WR1", "starter": True})
        self.assertEqual(pd["rows"][1]["start"], {"depth": None, "starter": False})
        self.assertNotIn("start", pd["rows"][2])           # a team whose chart was not fetched gets no guess

    def test_parse_chart(self):
        import fetch_depth_charts as fd
        ath = lambda i: {"id": i}
        chart = [{"positions": {"lde": {"athletes": [ath("1")]}}}, {"positions": {
            "qb": {"athletes": [ath("5"), ath("6")]}, "wr1": {"athletes": [ath("7"), ath("5")]}, "rb": {"athletes": [ath("8")]}}}]
        self.assertEqual(fd.parse_chart(chart), {"5": ("QB", True), "6": ("QB (2nd)", False), "7": ("WR1", True), "8": ("RB", True)})


class Synthetic(unittest.TestCase):
    def test_gate_and_force(self):
        with tempfile.TemporaryDirectory() as t:
            src = make_src(Path(t) / "src", "sheet_skipped"); dest = Path(t) / "dest"
            self.assertFalse(ex.export_league("nba", src, dest, log=lambda m: None))
            self.assertFalse(dest.exists())
            self.assertTrue(ex.export_league("nba", src, dest, force=True, log=lambda m: None))
            self.assertEqual(json.loads((dest / "a.json").read_text())["rows"], [["x", 1, ""], ["y", 2.5, "N/A"]])
            self.assertEqual(json.loads((dest / "prop_data.json").read_text())["cats"][0][0], "Points")

    def test_skip_keeps_previous(self):
        with tempfile.TemporaryDirectory() as t:
            src = make_src(Path(t) / "src"); dest = Path(t) / "dest"
            ex.export_league("nba", src, dest, log=lambda m: None)
            make_src(src, "sheet_skipped")
            ex.export_league("nba", src, dest, log=lambda m: None)
            self.assertTrue((dest / "a.json").exists())


class RealData(unittest.TestCase):
    def test_counts_match_csv(self):
        found = 0
        for lg, src in ex.LEAGUES.items():
            if not (src / "last_run.json").exists(): continue
            with tempfile.TemporaryDirectory() as t:
                dest = Path(t) / lg
                self.assertTrue(ex.export_league(lg, dest=dest, force=True, log=lambda m: None))
                for p in src.glob("*.csv"):
                    with open(p, newline="", encoding="utf-8-sig") as f:
                        rows = list(csv.reader(f))
                    j = json.loads((dest / f"{p.stem}.json").read_text(encoding="utf-8"))
                    self.assertEqual(j["columns"], rows[0], p)
                    self.assertEqual(len(j["rows"]), len([r for r in rows[1:] if r]), p)
                    self.assertTrue(all(len(r) == len(rows[0]) for r in j["rows"]), p)
                    found += 1
                want = json.loads((src / "last_run.json").read_text(encoding="utf-8")); want.pop("xlsx", None)
                self.assertEqual(json.loads((dest / "meta.json").read_text(encoding="utf-8")), want)
        self.assertGreater(found, 0)


if __name__ == "__main__":
    unittest.main()


class NoChange(unittest.TestCase):
    def test_rerun_with_only_new_timestamps_keeps_files(self):
        with tempfile.TemporaryDirectory() as t:
            src = make_src(Path(t) / "src"); dest = Path(t) / "dest"
            def stamp(u, note):
                (src / "last_run.json").write_text(json.dumps({"status": "sheet_updated", "meta": {"updated": u, "upcoming_note": note}}))
                (src / "prop_data.json").write_text(json.dumps({"rows": [], "W": 10, "stamp": u, "league": "nba"}))
            def dash(u): (src / "dashboard.csv").write_text(f"Title,\nLast updated,{u}\nUpcoming,Built {u}. Players\n", encoding="utf-8")
            dash("2026-12-11 06:00 CST")
            stamp("2026-12-11 06:00 CST", "Fri — 3 games. Built 2026-12-11 06:00 CST. Players: x")
            ex.export_league("nba", src, dest, log=lambda m: None)
            before = (dest / "meta.json").read_text(encoding="utf-8")
            dash("2026-12-11 07:05 CST")
            stamp("2026-12-11 07:05 CST", "Fri — 3 games. Built 2026-12-11 07:05 CST. Players: x")
            ex.export_league("nba", src, dest, log=lambda m: None)
            self.assertEqual((dest / "meta.json").read_text(encoding="utf-8"), before)
            (src / "a.csv").write_text("Name,Score,Name2\nx,9,\n", encoding="utf-8")
            ex.export_league("nba", src, dest, log=lambda m: None)
            self.assertEqual(json.loads((dest / "a.json").read_text())["rows"], [["x", 9, ""]])
