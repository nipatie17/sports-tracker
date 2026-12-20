"""Python reference of the Sets / Slip Checker rules (BUILD_BRIEF Phase 4). Written independently of site/proptools.js and
compared against it by tests/test_tools_parity.py. Exact arithmetic (Fractions), so ties are real ties -> roster order."""
import re
from fractions import Fraction as F

CAP, BACKUPS = 300, 4
PICKS = {"nba": 8, "nfl": 8, "cfb": 6}
NUMRE = re.compile(r"^[-+]?(\d+\.?\d*|\.\d+)$")


def is_num(s):
    return bool(NUMRE.match(str(s if s is not None else "").strip()))


def blank(s):
    return str(s if s is not None else "").strip() == ""


def safety(h, n, h10, n10, q):
    return F(55, 100) * F(h + 1, n + 2) + F(45, 100) * F(h10, n10) - (F(5, 100) if q else 0)


def pct(a, b):                      # round half up
    return int((F(100 * a, b) + F(1, 2)) // 1)


def margin(line):
    x = F(str(line).strip()) * F(3, 40) * 10           # 0.075 * line, in tenths
    return max(F(6, 10), F(int(x + F(1, 2)), 10))      # floor(x+.5)/10, at least 0.6


def fmt_margin(m):
    return f"{float(m):g}"


def stats(vals, line):
    L = F(str(line).strip()); fv = [F(str(v)) for v in vals]
    b10, b5 = fv[:10], fv[:5]; m = margin(line)
    return dict(n=len(fv), ov=sum(v > L for v in fv), un=sum(v < L for v in fv), n10=len(b10), ov10=sum(v > L for v in b10),
                un10=sum(v < L for v in b10), n5=len(b5), ov5=sum(v > L for v in b5), un5=sum(v < L for v in b5), m=m,
                near=sum(L - m <= v <= L + m for v in b10), b10=list(vals[:10]))


def flags(note, hits, n, h10, n10, near, m, av):
    out = []
    if av == "OUT": out.append("LISTED OUT")
    if av == "Q": out.append("Questionable (voids if he sits)")
    if re.match(r"(Did not play|No stats recorded|Just back|Missed)", note or ""): out.append("Recent absence (see note)")
    if n < 3: out.append("Under 3 games")
    elif F(hits, n) < F(6, 10) or F(h10, n10) < F(7, 10): out.append("Below usual bar")
    if 3 <= n < 8: out.append("Small sample")
    if near >= 3: out.append(f"{near} of last 10 within {fmt_margin(m)} of the line")
    return "; ".join(out)


def set_size(league, size):
    mx = PICKS[league]
    try: n = int(float(size))
    except (TypeError, ValueError): return mx
    return n if 2 <= n <= mx else mx


def make_pick(row, cat, side, line, st, sc, use=None):
    over = side == "Over"
    hits, h10, h5 = (st["ov"], st["ov10"], st["ov5"]) if over else (st["un"], st["un10"], st["un5"])
    p = dict(id=row["id"], player=row["player"], team=row["team"], category=cat, side=side, line=str(line).strip(), hits=hits, n=st["n"],
             hits10=h10, n10=st["n10"], hits5=h5, n5=st["n5"], last10=st["b10"], safety=int((sc * 100 + F(1, 2)) // 1),
             status=row.get("status") or "", flags=flags(row.get("note"), hits, st["n"], h10, st["n10"], st["near"], st["m"], row.get("avail")),
             note=row.get("note") or "")
    if use: p["use"] = use
    return p


def set_sizes(league, sizes):
    a = list(sizes[:6]) if isinstance(sizes, list) and sizes else [sizes, sizes]
    return [set_size(league, n) for n in a]


def compute_sets(prop, lines, league, sizes=None, swaps=None):
    N = set_sizes(league, sizes); cats = [c[0] for c in prop["cats"]]
    used = [r for r in prop["rows"] if any(c in lines.get(r["id"], {}) and not blank(lines[r["id"]][c].get("line")) for c in cats)]
    total = len(used); used = used[:CAP]
    people = []
    for idx, row in enumerate(used):
        scores = {}; side = {}; sts = {}
        for k, c in enumerate(cats):
            e = lines[row["id"]].get(c)
            if not e or not is_num(e.get("line")): continue
            st = stats(row["blocks"][k], e["line"]); sts[k] = st
            if st["n"] < 3 or row.get("avail") == "OUT": continue
            q = row.get("avail") == "Q"
            cand = [("Over", safety(st["ov"], st["n"], st["ov10"], st["n10"], q))]
            if not e.get("only"): cand.append(("Under", safety(st["un"], st["n"], st["un10"], st["n10"], q)))
            sd, sc = max(cand, key=lambda t: t[1])        # max keeps the first on a tie -> Over
            if sc > 0: scores[k] = sc; side[k] = sd
        people.append(dict(row=row, idx=idx, scores=scores, side=side, sts=sts))

    def best(p, skip):
        ok = [k for k in p["scores"] if k not in skip]
        return max(ok, key=lambda k: (p["scores"][k], -k)) if ok else None

    def top(pairs, n):
        ok = [(p, k) for p, k in pairs if k is not None]
        return sorted(ok, key=lambda t: (-t[0]["scores"][t[1]], t[0]["idx"]))[:n]

    taken = [set() for _ in people]; slots = []
    for n in N:
        chosen = top([(p, best(p, taken[p["idx"]])) for p in people], n)
        for p, k in chosen: taken[p["idx"]].add(k)
        slots.append([(p, k, "") for p, k in chosen])
    key_of = lambda p, k: p["row"]["id"] + "|" + cats[k]
    stale = 0
    for i, cur in enumerate(slots):
        for out, inn in (swaps or {}).get(str(i), {}).items():
            j = next((j for j, (p, k, _) in enumerate(cur) if key_of(p, k) == out), None)
            pid, _, cname = inn.rpartition("|")
            q = next((p for p in people if p["row"]["id"] == pid), None)
            k = cats.index(cname) if cname in cats else None
            if j is None and q is not None and k in q["scores"]:
                if any(key_of(p, kk) == inn for p, kk, _ in cur): continue
                j = next((b for b in range(len(cur) - 1, -1, -1) if not cur[b][2]), None)
            ok = j is not None and q is not None and k in q["scores"] and all(
                (a == i and b == j) or x is not q or (a != i and xk != k) for a, st_ in enumerate(slots) for b, (x, xk, _) in enumerate(st_))
            if ok: cur[j] = (q, k, out)
            else: stale += 1

    def free(p): return [i + 1 for i, cur in enumerate(slots) if all(x is not p for x, _, _ in cur)]

    def use_of(p):
        f = free(p)
        if len(f) == len(N) and len(N) > 1: return "Either set" if len(N) == 2 else "Any set"
        return f"Set {f[0]} only" if len(f) == 1 else "Sets " + ", ".join(map(str, f))

    back = top([(p, best(p, {k for cur in slots for x, k, _ in cur if x is p}) if free(p) else None) for p in people], BACKUPS)

    def build(p, k, frm="", use=None):
        e = lines[p["row"]["id"]][cats[k]]
        d = make_pick(p["row"], cats[k], p["side"][k], e["line"], p["sts"][k], p["scores"][k], use)
        d.update(key=key_of(p, k), swappedFrom=frm)
        return d
    sets = [[build(p, k, frm) for p, k, frm in cur] for cur in slots]
    bkp = [build(p, k, "", use_of(p)) for p, k in back]
    detail, member = {}, {}
    for p in people:
        for k, c in enumerate(cats):
            if k not in p["sts"]: continue
            if k in p["scores"]: d = dict(side=p["side"][k], safety=int((p["scores"][k] * 100 + F(1, 2)) // 1), why="")
            else: d = dict(side="", safety=None, why="Out" if p["row"].get("avail") == "OUT" else "Under 3 games" if p["sts"][k]["n"] < 3 else "Too low")
            detail.setdefault(p["row"]["id"], {})[c] = d
    for n, lst in enumerate(sets, 1):
        for x in lst: member.setdefault(x["id"], {}).setdefault(x["category"], []).append(f"Set {n}")
    for x in bkp: member.setdefault(x["id"], {}).setdefault(x["category"], []).append(f"Backup ({x['use']})")
    return dict(
        sizes=N, nWith=total, capped=total > CAP, detail=detail, member=member,
        sets=sets, backups=bkp, stale=stale,
        leftOut=[f"{p['row']['player']} ({p['row']['team']})" for p in people if p["row"].get("avail") == "OUT"],
        leftShort=[f"{p['row']['player']} ({p['row']['team']})" for p in people if not p["scores"] and p["row"].get("avail") != "OUT"])


def slip_leg(prop, pid, cat, line, typ):
    row = next((r for r in prop["rows"] if r["id"] == pid), None)
    cats = [c[0] for c in prop["cats"]]
    if row is None or cat not in cats or not is_num(line): return None
    st = stats(row["blocks"][cats.index(cat)], line); oo = typ == "Over only"; n = st["n"]
    leg = dict(player=row["player"], team=row["team"], category=cat, line=str(line).strip(), type="Over only" if oo else "O/U", n=n,
               ov=st["ov"], un=None if oo else st["un"], n10=st["n10"], ov10=st["ov10"], un10=None if oo else st["un10"], n5=st["n5"],
               ov5=st["ov5"], un5=None if oo else st["un5"], last10=st["b10"], status=row.get("status") or "", avail=row.get("avail"),
               note=row.get("note") or "", better="", flags="", rate=None, rate10=None)
    if n == 0:
        leg["flags"] = "No games in this category"; return leg
    so = safety(st["ov"], n, st["ov10"], st["n10"], False); su = safety(st["un"], n, st["un10"], st["n10"], False)
    leg["better"] = "Over" if (oo or so >= su) else "Under"
    bh, b10 = (st["un"], st["un10"]) if leg["better"] == "Under" else (st["ov"], st["ov10"])
    leg["flags"] = flags(row.get("note"), bh, n, b10, st["n10"], st["near"], st["m"], row.get("avail"))
    leg["rate"] = dict(a=bh, b=n); leg["rate10"] = dict(a=b10, b=st["n10"])
    return leg


def slip_summary(legs):
    ok = [l for l in legs if l and l["rate"]]

    def weakest(key):
        w = None
        for l in ok:
            if w is None or F(l[key]["a"], l[key]["b"]) < F(w[key]["a"], w[key]["b"]): w = l
        return w
    txt = lambda l, key, tail: f"{l['player']} {l['category']} {l['better']} {l['line']}: {pct(l[key]['a'], l[key]['b'])}% of {tail}"
    w1, w2 = weakest("rate"), weakest("rate10")
    risky = [l["player"] for l in legs if l and l.get("avail") in ("OUT", "Q")]
    return dict(entered=len(ok), weakSeason=txt(w1, "rate", "games") if w1 else "", weakLast10=txt(w2, "rate10", "last 10") if w2 else "",
                belowBar=f"{sum('Below usual bar' in l['flags'] for l in ok)} of {len(ok)}" if ok else "",
                outOrQ=(", ".join(risky) if risky else "none") if ok else "")
