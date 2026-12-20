"""Phase 4 checks: Python reference vs site/proptools.js on the real data, plus rule tests on the JS implementation."""
import json, random, sys, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import sets_reference as ref
from py_mini_racer import MiniRacer

JS = MiniRacer()
JS.eval((ROOT / "site" / "proptools.js").read_text(encoding="utf-8"))


def prop(lg):
    p = ROOT / "site" / "data" / lg / "prop_data.json"
    if not p.exists(): raise unittest.SkipTest(f"no {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def js(fn, *args):
    return json.loads(JS.eval(f"JSON.stringify(PropTools.{fn}(" + ",".join(f"JSON.parse({json.dumps(json.dumps(a))})" if not isinstance(a, str) else json.dumps(a) for a in args) + "))"))


def sample_lines(pd, seed, share=0.25, every_player=False):
    """Deterministic lines near each player's own values; includes Over Only ticks, text, blanks and a few lines on empty categories."""
    rnd = random.Random(seed); cats = [c[0] for c in pd["cats"]]; out = {}
    for r in pd["rows"]:
        if not every_player and rnd.random() > share and r["avail"] == "": continue
        e = {}
        for k, c in enumerate(cats):
            vals = r["blocks"][k]; roll = rnd.random()
            if roll < 0.35: continue
            if roll < 0.40: e[c] = {"line": "abc", "only": False}; continue
            if roll < 0.45: e[c] = {"line": "  ", "only": rnd.random() < .5}; continue
            base = sorted(vals)[len(vals) // 2] if vals else rnd.choice([10, 20, 50])
            e[c] = {"line": str(round(max(0, base + rnd.choice([-3, -1.5, -.5, 0, .5, 1.5, 3, 7])) * 2) / 2), "only": rnd.random() < .3}
        if e: out[r["id"]] = e
    return out


class Parity(unittest.TestCase):
    def test_sets_identical_all_leagues(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg)
            for seed, kw in ((1, {}), (2, {"share": .6}), (3, {"every_player": True})):
                lines = sample_lines(pd, seed, **kw)
                # None / out of range / junk mean the maximum; a list is one size per set (1 to 6 sets)
                for size in (None, 2, 3, 99, "x", [3], [2, 5], [4, 2, 6], [6, 6, 6, 6, 6, 6], [2] * 9):
                    a, b = ref.compute_sets(pd, lines, lg, size), js("computeSets", pd, lines, lg, size)
                    self.assertEqual(a, b, f"{lg} seed {seed} size {size}")
                self.assertTrue(a["sets"][0], f"{lg} seed {seed}: sample produced no picks")
                # swaps: one legal swap per set, plus stale and illegal ones that must be ignored
                size = [4, 3, 2]; base = ref.compute_sets(pd, lines, lg, size); swaps = {}
                for i in range(3):
                    if not base["sets"][i]: continue
                    out = base["sets"][i][-1]["key"]; opts = js("swapOptions", pd, lines, lg, size, swaps, i, out)
                    if opts: swaps[str(i)] = {out: opts[0]["key"]}
                swaps.setdefault("0", {})["nobody|Points"] = "nobody|Points"
                if len(base["sets"][0]) > 1: swaps["0"][base["sets"][0][0]["key"]] = base["sets"][0][1]["key"]
                a, b = ref.compute_sets(pd, lines, lg, size, swaps), js("computeSets", pd, lines, lg, size, swaps)
                self.assertEqual(a, b, f"{lg} seed {seed} swaps {swaps}")
                self.assertGreaterEqual(a["stale"], 1)

    def test_slip_identical_all_leagues(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg); cats = [c[0] for c in pd["cats"]]; rnd = random.Random(7); legs_a, legs_b = [], []
            for r in rnd.sample(pd["rows"], 40):
                k = rnd.randrange(len(cats)); vals = r["blocks"][k]
                line = str(round((sorted(vals)[len(vals) // 2] if vals else 20) * 2 + rnd.choice([-1, 0, 1])) / 2)
                typ = rnd.choice(["O/U", "Over only"])
                la, lb = ref.slip_leg(pd, r["id"], cats[k], line, typ), js("slipLeg", pd, r["id"], cats[k], line, typ)
                self.assertEqual(la, lb, f"{lg} {r['player']}"); legs_a.append(la); legs_b.append(lb)
            self.assertEqual(ref.slip_summary(legs_a), js("slipSummary", legs_b))
            self.assertIsNone(js("slipLeg", pd, pd["rows"][0]["id"], cats[0], "x", "O/U"))


class Rules(unittest.TestCase):
    def setUp(self): self.pd = prop("nba"); self.cats = [c[0] for c in self.pd["cats"]]

    def run_sets(self, lines, lg="nba"): return js("computeSets", self.pd, lines, lg)

    def assert_rules(self, res, where):
        seen = set()
        for i, st_ in enumerate(res["sets"]):
            self.assertLessEqual(len(st_), res["sizes"][i], where)
            ids = [p["id"] for p in st_]; self.assertEqual(len(ids), len(set(ids)), f"{where} set {i+1} repeats a player")
            for p in st_:
                self.assertNotIn(p["key"], seen, f"{where} same player+category in two sets"); seen.add(p["key"])

    def test_no_repeats_and_no_cross_set_clash(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg)
            for seed in (1, 2, 3):
                lines = sample_lines(pd, seed, every_player=(seed == 3))
                for count in range(1, 7):
                    res = js("computeSets", pd, lines, lg, [ref.PICKS[lg]] * count); where = f"{lg} {seed} x{count}"
                    self.assertEqual(len(res["sets"]), count); self.assert_rules(res, where)
                    used = {p["key"] for s_ in res["sets"] for p in s_}
                    for b in res["backups"]:
                        self.assertNotIn(b["key"], used, where)
                        self.assertFalse(all(any(p["id"] == b["id"] for p in s_) for s_ in res["sets"]), where)
                    self.assertEqual(len({b["id"] for b in res["backups"]}), len(res["backups"]))

    def test_each_set_has_its_own_size_and_adding_sets_keeps_the_earlier_ones(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg); mx = ref.PICKS[lg]; lines = sample_lines(pd, 3, every_player=True)
            self.assertEqual(js("setSize", lg, 1), mx); self.assertEqual(js("setSize", lg, mx + 1), mx)
            sizes = [2, mx, 3, 4, 2, 5]
            res = js("computeSets", pd, lines, lg, sizes)
            self.assertEqual([len(s_) for s_ in res["sets"]], sizes); self.assertEqual(len(res["backups"]), 4)
            for count in range(1, 6):
                self.assertEqual(js("computeSets", pd, lines, lg, sizes[:count])["sets"], res["sets"][:count], f"{lg} {count}")
            self.assertEqual(len(js("computeSets", pd, lines, lg, [3] * 9)["sets"]), 6)

    def test_every_offered_swap_is_legal(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg); lines = sample_lines(pd, 2, share=.6); sizes = [4, 3, 5]
            base = js("computeSets", pd, lines, lg, sizes)
            for i, st_ in enumerate(base["sets"]):
                out = st_[0]["key"]; opts = js("swapOptions", pd, lines, lg, sizes, {}, i, out)
                self.assertTrue(opts, f"{lg} set {i+1}")
                self.assertNotIn(out, [o["key"] for o in opts])
                for o in opts:
                    res = js("computeSets", pd, lines, lg, sizes, {str(i): {out: o["key"]}})
                    self.assertEqual(res["stale"], 0, (lg, i, o["key"])); self.assertEqual(res["sets"][i][0]["key"], o["key"])
                    self.assertEqual(res["sets"][i][0]["swappedFrom"], out); self.assert_rules(res, f"{lg} swap {o['key']}")
                    for a, other in enumerate(res["sets"]):
                        if a != i: self.assertEqual(other, base["sets"][a])
            self.assertEqual(js("swapOptions", pd, lines, lg, sizes, {}, 0, "nobody|Points"), [])
            # the replaced pick is no longer in the set (lines or data changed): the chosen pick still goes in, in the weakest slot
            out = base["sets"][0][0]["key"]; pick = js("swapOptions", pd, lines, lg, sizes, {}, 0, out)[0]["key"]
            res = js("computeSets", pd, lines, lg, sizes, {"0": {"gone|Points": pick}})
            self.assertEqual((res["stale"], res["sets"][0][-1]["key"], len(res["sets"][0])), (0, pick, len(base["sets"][0])))
            self.assertEqual(res, ref.compute_sets(pd, lines, lg, sizes, {"0": {"gone|Points": pick}})); self.assert_rules(res, f"{lg} moved")

    def test_lines_detail_and_membership(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg); lines = sample_lines(pd, 2, share=.6)
            res = js("computeSets", pd, lines, lg, 4)
            for sec, label in ((0, "Set 1"), (1, "Set 2")):
                for p in res["sets"][sec]:
                    self.assertIn(label, res["member"][p["id"]][p["category"]])
                    self.assertEqual(res["detail"][p["id"]][p["category"]]["safety"], p["safety"])
                    self.assertEqual(res["detail"][p["id"]][p["category"]]["side"], p["side"])
            for p in res["backups"]:
                self.assertIn(f"Backup ({p['use']})", res["member"][p["id"]][p["category"]])
            for pid, cats_ in res["detail"].items():
                for c, d in cats_.items():       # a player-category is either scored or has a reason it is not
                    self.assertTrue((d["safety"] is not None) != bool(d["why"]), (pid, c, d))
            self.assertTrue(any(d["safety"] is not None for c in res["detail"].values() for d in c.values()))

    def test_start_info(self):
        nba = lambda gp, gs, l5, av="": {"avail": av, "start": {"gp": gp, "gs": gs, "last5": l5}}
        self.assertEqual(js("startInfo", "nba", nba(22, 22, [1] * 5)), {"expected": "Likely starts (5 of last 5)", "usually": "Usually starts (22 of 22)"})
        self.assertEqual(js("startInfo", "nba", nba(20, 1, [0] * 5))["expected"], "Likely bench (0 of last 5)")
        self.assertEqual(js("startInfo", "nba", nba(20, 1, [0] * 5))["usually"], "Usually comes off the bench (1 of 20)")
        self.assertEqual(js("startInfo", "nba", nba(20, 10, [1, 0, 1, 0, 0]))["expected"], "Toss-up (2 of last 5)")
        self.assertEqual(js("startInfo", "nba", nba(20, 10, [1, 0, 1, 0, 0]))["usually"], "Starts sometimes (10 of 20)")
        self.assertEqual(js("startInfo", "nba", nba(2, 2, [1, 1]))["expected"], "Too few games")
        self.assertEqual(js("startInfo", "nba", nba(22, 22, [1] * 5, "OUT"))["expected"], "Out")
        self.assertEqual(js("startInfo", "nba", {"avail": ""}), {"expected": "", "usually": ""})
        self.assertEqual(js("startInfo", "nfl", {"avail": "", "start": {"depth": "WR1", "starter": True}})["expected"], "Starter (WR1)")
        self.assertEqual(js("startInfo", "nfl", {"avail": "", "start": {"depth": "RB (2nd)", "starter": False}})["expected"], "Backup (RB (2nd))")
        self.assertEqual(js("startInfo", "nfl", {"avail": "", "start": {"depth": None, "starter": False}})["expected"], "Not on depth chart")
        self.assertEqual(js("startInfo", "cfb", {"avail": ""}), {"expected": "", "usually": ""})

    def test_over_only_never_gets_under_and_out_players_excluded(self):
        for lg in ("nba", "nfl"):
            pd = prop(lg); out_ids = {r["id"] for r in pd["rows"] if r["avail"] == "OUT"}
            lines = sample_lines(pd, 5, every_player=True)
            for e in lines.values():
                for c in e.values(): c["only"] = True
            res = js("computeSets", pd, lines, lg)
            for picks in res["sets"] + [res["backups"]]:
                for p in picks: self.assertEqual(p["side"], "Over")
            names_out = {(r["player"], r["team"]) for r in pd["rows"] if r["id"] in out_ids}
            for picks in res["sets"] + [res["backups"]]:
                for p in picks: self.assertNotIn((p["player"], p["team"]), names_out)
            self.assertTrue(res["leftOut"])

    def test_blank_lines_ignored(self):
        r = next(x for x in self.pd["rows"] if x["avail"] == "" and len(x["blocks"][0]) >= 5)
        res = self.run_sets({r["id"]: {c: {"line": "", "only": False} for c in self.cats}})
        self.assertEqual((res["nWith"], res["sets"][0], res["sets"][1], res["backups"]), (0, [], [], []))
        res = self.run_sets({r["id"]: {self.cats[0]: {"line": " ", "only": True}}})
        self.assertEqual(res["nWith"], 0)

    def test_clear_keeps_over_only(self):
        lines = {"a": {"Points": {"line": "20.5", "only": True}, "Assists": {"line": "5", "only": False}}, "b": {"Points": {"line": "9", "only": False}}}
        out = js("clearLines", lines)
        self.assertEqual(out, {"a": {"Points": {"line": "", "only": True}}})

    def test_export_import_roundtrip(self):
        all_ = {"nba": {"p1": {"Points": {"line": "20.5", "only": True}}}, "cfb": {}}
        txt = JS.eval(f"PropTools.exportLines(JSON.parse({json.dumps(json.dumps(all_))}))")
        back = js("parseImport", txt)
        self.assertEqual(back["nba"], all_["nba"])
        with self.assertRaises(Exception): js("parseImport", "{}")

    def test_nba_has_threes_made_category(self):
        self.assertEqual([c[0] for c in self.pd["cats"]][-1], "3PM")
        r = next(x for x in self.pd["rows"] if x["player"] == "Stephen Curry")
        self.assertEqual(len(r["blocks"]), 8)
        leg = js("slipLeg", self.pd, r["id"], "3PM", "2.5", "O/U")
        self.assertGreater(leg["n"], 0)

    def test_tatum_spot_check(self):
        r = next(x for x in self.pd["rows"] if x["player"] == "Jayson Tatum" and x["team"] == "BOS")
        # the brief's figures are for games through Dec 10, 2026 (22 games). Values are newest first and the data keeps
        # growing, so look only at the oldest 22.
        r["blocks"] = [v[-22:] for v in r["blocks"]]
        leg = js("slipLeg", self.pd, r["id"], "Pts+Reb", "22.5", "O/U")
        self.assertEqual((leg["ov"], leg["n"], leg["ov10"], leg["n10"]), (21, 22, 10, 10))
        self.assertEqual(leg["better"], "Over")

    def test_exact_line_counts_for_neither(self):
        r = next(x for x in self.pd["rows"] if x["blocks"][0])
        v = r["blocks"][0][0]
        leg = js("slipLeg", self.pd, r["id"], "Points", str(v), "O/U")
        self.assertEqual(leg["ov"] + leg["un"] + sum(1 for x in r["blocks"][0] if x == v), leg["n"])


if __name__ == "__main__":
    unittest.main()
