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
                for size in (None, 2, 3, 5, 99, "x"):       # None / out of range / junk mean the league maximum
                    a, b = ref.compute_sets(pd, lines, lg, size), js("computeSets", pd, lines, lg, size)
                    self.assertEqual(a, b, f"{lg} seed {seed} size {size}")
                self.assertTrue(a["set1"], f"{lg} seed {seed}: sample produced no picks")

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

    def test_no_repeats_and_no_cross_set_clash(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg)
            for seed in (1, 2, 3):
                res = js("computeSets", pd, sample_lines(pd, seed, every_player=(seed == 3)), lg)
                n = ref.PICKS[lg]
                self.assertLessEqual(len(res["set1"]), n); self.assertLessEqual(len(res["set2"]), n)
                for s in ("set1", "set2"):
                    names = [(p["player"], p["team"]) for p in res[s]]
                    self.assertEqual(len(names), len(set(names)), f"{lg} {s} repeats a player")
                k1 = {(p["player"], p["team"]): p["category"] for p in res["set1"]}
                for p in res["set2"]:
                    self.assertNotEqual(k1.get((p["player"], p["team"])), p["category"], f"{lg} same player+category in both sets")
                for b in res["backups"]:
                    key = (b["player"], b["team"]); c2 = {(p["player"], p["team"]): p["category"] for p in res["set2"]}
                    in1, in2 = key in k1, key in c2
                    if b["use"] == "Either set": self.assertFalse(in1 or in2)
                    elif b["use"] == "Set 1 only": self.assertTrue(not in1 and in2 and c2[key] != b["category"])
                    elif b["use"] == "Set 2 only": self.assertTrue(in1 and not in2 and k1[key] != b["category"])
                    else: self.fail(b["use"])
                self.assertEqual(len({(b["player"], b["team"]) for b in res["backups"]}), len(res["backups"]))

    def test_set_size_two_to_max(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg); mx = ref.PICKS[lg]; lines = sample_lines(pd, 3, every_player=True)
            self.assertEqual(js("setSize", lg, 1), mx); self.assertEqual(js("setSize", lg, mx + 1), mx)
            for n in range(2, mx + 1):
                res = js("computeSets", pd, lines, lg, n)
                self.assertEqual((res["size"], len(res["set1"]), len(res["set2"])), (n, n, n), f"{lg} size {n}")
                self.assertEqual(len(res["backups"]), 4)
            # a smaller set is the top of the bigger one
            big, small = js("computeSets", pd, lines, lg, mx), js("computeSets", pd, lines, lg, 2)
            self.assertEqual([p["id"] for p in small["set1"]], [p["id"] for p in big["set1"]][:2])

    def test_lines_detail_and_membership(self):
        for lg in ("nba", "nfl", "cfb"):
            pd = prop(lg); lines = sample_lines(pd, 2, share=.6)
            res = js("computeSets", pd, lines, lg, 4)
            for sec, label in (("set1", "Set 1"), ("set2", "Set 2")):
                for p in res[sec]:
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
            for sec in ("set1", "set2", "backups"):
                for p in res[sec]: self.assertEqual(p["side"], "Over")
            names_out = {(r["player"], r["team"]) for r in pd["rows"] if r["id"] in out_ids}
            for sec in ("set1", "set2", "backups"):
                for p in res[sec]: self.assertNotIn((p["player"], p["team"]), names_out)
            self.assertTrue(res["leftOut"])

    def test_blank_lines_ignored(self):
        r = next(x for x in self.pd["rows"] if x["avail"] == "" and len(x["blocks"][0]) >= 5)
        res = self.run_sets({r["id"]: {c: {"line": "", "only": False} for c in self.cats}})
        self.assertEqual((res["nWith"], res["set1"], res["set2"], res["backups"]), (0, [], [], []))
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
