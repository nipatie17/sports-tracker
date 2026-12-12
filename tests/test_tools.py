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
                a, b = ref.compute_sets(pd, lines, lg), js("computeSets", pd, lines, lg)
                self.assertEqual(a, b, f"{lg} seed {seed}")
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
