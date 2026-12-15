/* Lines / Sets / Slip Checker logic. Port of the PROP TOOLS block in the tracker scripts (pt_calc_values, pt_sets_values,
   pt_slip_values, pt_flag_expr). Pure functions, no DOM. All scores are exact fractions {num, den}: safety = num/den, so ties
   are real ties and are broken by roster order (earlier row first). */
(function (root) {
  "use strict";
  const CAP = 300, BACKUPS = 4;
  const CFG = { nba: { picks: 8, legs: 10 }, nfl: { picks: 8, legs: 10 }, cfb: { picks: 6, legs: 6 } };

  const isNum = s => /^[-+]?(\d+\.?\d*|\.\d+)$/.test(String(s == null ? "" : s).trim());
  const blank = s => String(s == null ? "" : s).trim() === "";
  const count = (vals, f) => { let c = 0; for (const v of vals) if (f(v)) c++; return c; };

  // 0.55*(hits+1)/(n+2) + 0.45*h10/n10 - 0.05 if Questionable, as an exact fraction
  function score(h, n, h10, n10, q) {
    return { num: 11 * (h + 1) * n10 + 9 * h10 * (n + 2) - (q ? (n + 2) * n10 : 0), den: 20 * (n + 2) * n10 };
  }
  const cmpScore = (a, b) => a.num * b.den - b.num * a.den;
  const safetyPct = s => Math.floor((200 * s.num + s.den) / (2 * s.den));   // 100*score, halves round up
  const pctRound = (a, b) => Math.floor((200 * a + b) / (2 * b));

  // every number the tools need for one player's values (newest first) against one line
  function stats(vals, lineStr) {
    const L = Number(String(lineStr).trim()), b10 = vals.slice(0, 10), b5 = vals.slice(0, 5);
    const m10 = Math.floor(0.75 * L + 0.5 + 1e-9), m = Math.max(0.6, m10 / 10);     // MAX(0.6, ROUND(0.075*line, 1))
    return {
      L, n: vals.length, ov: count(vals, v => v > L), un: count(vals, v => v < L),
      n10: b10.length, ov10: count(b10, v => v > L), un10: count(b10, v => v < L),
      n5: b5.length, ov5: count(b5, v => v > L), un5: count(b5, v => v < L),
      m, near: count(b10, v => v >= L - m - 1e-9 && v <= L + m + 1e-9), b10
    };
  }

  function flags(note, hits, n, h10, n10, near, m, av) {
    const f = [];
    if (av === "OUT") f.push("LISTED OUT");
    if (av === "Q") f.push("Questionable (voids if he sits)");
    if (/^(Did not play|No stats recorded|Just back|Missed)/.test(note || "")) f.push("Recent absence (see note)");
    if (n < 3) f.push("Under 3 games");
    else if (hits * 10 < 6 * n || h10 * 10 < 7 * n10) f.push("Below usual bar");
    if (n >= 3 && n < 8) f.push("Small sample");
    if (near >= 3) f.push(near + " of last 10 within " + m + " of the line");
    return f.join("; ");
  }

  function makePick(row, cats, k, side, lineStr, st, s, use) {
    const over = side === "Over";
    const hits = over ? st.ov : st.un, h10 = over ? st.ov10 : st.un10, h5 = over ? st.ov5 : st.un5;
    const p = {
      id: row.id, player: row.player, team: row.team, category: cats[k], side, line: String(lineStr).trim(),
      hits, n: st.n, hits10: h10, n10: st.n10, hits5: h5, n5: st.n5, last10: st.b10.slice(),
      safety: safetyPct(s), status: row.status || "", flags: flags(row.note, hits, st.n, h10, st.n10, st.near, st.m, row.avail),
      note: row.note || ""
    };
    if (use) p.use = use;
    return p;
  }

  /* lines: {playerId: {categoryName: {line: "22.5", only: true}}}  ->  Sets result.
     size = picks per set, from 2 up to the league maximum (8 NBA/NFL, 6 college football); anything else means the maximum. */
  function setSize(league, size) {
    const max = CFG[league].picks, n = Math.floor(Number(size));
    return Number.isFinite(n) && n >= 2 && n <= max ? n : max;
  }
  function computeSets(prop, lines, league, size) {
    const N = setSize(league, size), cats = prop.cats.map(c => c[0]), K = cats.length;
    const withLines = [];
    prop.rows.forEach(r => { const e = lines[r.id]; if (e && cats.some(c => e[c] && !blank(e[c].line))) withLines.push(r); });
    const used = withLines.slice(0, CAP);
    const P = used.map((row, idx) => {
      const e = lines[row.id], S = [], info = [];
      for (let k = 0; k < K; k++) {
        const ent = e[cats[k]];
        if (!ent || !isNum(ent.line)) { S.push(null); info.push(null); continue; }
        const st = stats(row.blocks[k] || [], ent.line), q = row.avail === "Q";
        let sO = null, sU = null;
        if (st.n >= 3 && row.avail !== "OUT") {
          sO = score(st.ov, st.n, st.ov10, st.n10, q);
          if (!ent.only) sU = score(st.un, st.n, st.un10, st.n10, q);
        }
        let best = null, side = "";
        if (sO) { best = sO; side = "Over"; }
        if (sU && (!best || cmpScore(sU, sO) > 0)) { best = sU; side = "Under"; }
        if (best && best.num <= 0) best = null;      // a score of 0 or less is never picked (side stays blank in the sheet)
        S.push(best); info.push({ st, side });
      }
      const pickBest = skip => { let b = -1; for (let k = 0; k < K; k++) if (k !== skip && S[k] && (b < 0 || cmpScore(S[k], S[b]) > 0)) b = k; return b; };
      const c1 = pickBest(-1), c2 = c1 < 0 ? -1 : pickBest(c1);
      return { row, idx, S, info, c1, c2, in1: false, in2: false };
    });
    const top = (list, key, n) => list.filter(p => key(p)).sort((a, b) => cmpScore(key(b), key(a)) || a.idx - b.idx).slice(0, n);
    const s1 = p => p.c1 >= 0 ? p.S[p.c1] : null, s2 = p => p.c2 >= 0 ? p.S[p.c2] : null;
    const set1 = top(P, s1, N); set1.forEach(p => p.in1 = true);
    const v2 = p => p.in1 ? s2(p) : s1(p);
    const set2 = top(P, v2, N); set2.forEach(p => p.in2 = true);
    const vB = p => (p.in1 && p.in2) ? null : (p.in1 || p.in2) ? s2(p) : s1(p);
    const back = top(P, vB, BACKUPS);
    const build = (p, k, use) => makePick(p.row, cats, k, p.info[k].side, (lines[p.row.id][cats[k]].line), p.info[k].st, p.S[k], use);
    const s1p = set1.map(p => build(p, p.c1)), s2p = set2.map(p => build(p, p.in1 ? p.c2 : p.c1));
    const bkp = back.map(p => build(p, (p.in1 || p.in2) ? p.c2 : p.c1, p.in1 ? "Set 2 only" : p.in2 ? "Set 1 only" : "Either set"));
    // detail: every player-category with a numeric line (side and safety, or why it cannot be picked)
    // member: where each player-category landed ("Set 1", "Set 2", "Backup (Set 1 only)" ...)
    const detail = {}, member = {};
    P.forEach(p => cats.forEach((c, k) => {
      if (!p.info[k]) return;
      const d = { side: "", safety: null, why: "" };
      if (p.S[k]) { d.side = p.info[k].side; d.safety = safetyPct(p.S[k]); }
      else d.why = p.row.avail === "OUT" ? "Out" : p.info[k].st.n < 3 ? "Under 3 games" : "Too low";
      (detail[p.row.id] = detail[p.row.id] || {})[c] = d;
    }));
    const mark = (list, label) => list.forEach(x => { const m = (member[x.id] = member[x.id] || {}); (m[x.category] = m[x.category] || []).push(label(x)); });
    mark(s1p, () => "Set 1"); mark(s2p, () => "Set 2"); mark(bkp, x => "Backup (" + x.use + ")");
    return {
      size: N, nWith: withLines.length, capped: withLines.length > CAP, detail, member,
      set1: s1p, set2: s2p, backups: bkp,
      leftOut: P.filter(p => p.row.avail === "OUT").map(p => p.row.player + " (" + p.row.team + ")"),
      leftShort: P.filter(p => p.c1 < 0 && p.row.avail !== "OUT").map(p => p.row.player + " (" + p.row.team + ")")
    };
  }

  /* one Slip Checker leg; null when the player, category or numeric line is missing */
  function slipLeg(prop, playerId, catName, lineStr, type) {
    const row = prop.rows.find(r => r.id === playerId), k = prop.cats.findIndex(c => c[0] === catName);
    if (!row || k < 0 || !isNum(lineStr)) return null;
    const st = stats(row.blocks[k] || [], lineStr), oo = type === "Over only", n = st.n;
    const leg = { player: row.player, team: row.team, category: catName, line: String(lineStr).trim(), type: oo ? "Over only" : "O/U",
      n, ov: st.ov, un: oo ? null : st.un, n10: st.n10, ov10: st.ov10, un10: oo ? null : st.un10, n5: st.n5, ov5: st.ov5, un5: oo ? null : st.un5,
      last10: st.b10.slice(), status: row.status || "", avail: row.avail, note: row.note || "", better: "", flags: "", rate: null, rate10: null };
    if (n === 0) { leg.flags = "No games in this category"; return leg; }
    const sO = score(st.ov, n, st.ov10, st.n10, false), sU = score(st.un, n, st.un10, st.n10, false);
    leg.better = (oo || cmpScore(sO, sU) >= 0) ? "Over" : "Under";
    const bh = leg.better === "Under" ? st.un : st.ov, b10 = leg.better === "Under" ? st.un10 : st.ov10;
    leg.flags = flags(row.note, bh, n, b10, st.n10, st.near, st.m, row.avail);
    leg.rate = { a: bh, b: n }; leg.rate10 = { a: b10, b: st.n10 };
    return leg;
  }
  const pctText = (a, b) => b === 0 ? "no games" : a + " of " + b + " (" + pctRound(a, b) + "%)";

  function slipSummary(legs) {
    const ok = legs.filter(l => l && l.rate);
    const weakest = key => { let w = null; ok.forEach(l => { if (!w || l[key].a * w[key].b < w[key].a * l[key].b) w = l; }); return w; };
    const txt = (l, key, tail) => l.player + " " + l.category + " " + l.better + " " + l.line + ": " + pctRound(l[key].a, l[key].b) + "% of " + tail;
    const w1 = weakest("rate"), w2 = weakest("rate10");
    const risky = legs.filter(l => l && (l.avail === "OUT" || l.avail === "Q")).map(l => l.player);
    return {
      entered: ok.length,
      weakSeason: w1 ? txt(w1, "rate", "games") : "", weakLast10: w2 ? txt(w2, "rate10", "last 10") : "",
      belowBar: ok.length ? ok.filter(l => l.flags.indexOf("Below usual bar") >= 0).length + " of " + ok.length : "",
      outOrQ: ok.length ? (risky.length ? risky.join(", ") : "none") : ""
    };
  }

  /* lines storage helpers. lines = {playerId: {categoryName: {line: "22.5", only: true}}} */
  function clearLines(lines) {          // erase every line number, keep the Over Only ticks
    const out = {};
    Object.keys(lines || {}).forEach(id => {
      const e = {};
      Object.keys(lines[id]).forEach(c => { if (lines[id][c] && lines[id][c].only) e[c] = { line: "", only: true }; });
      if (Object.keys(e).length) out[id] = e;
    });
    return out;
  }
  function exportLines(all) { return JSON.stringify({ app: "tracker-lines", version: 1, leagues: all }, null, 1); }
  function parseImport(text) {          // -> {league: lines}; throws on anything that is not an export
    const d = JSON.parse(String(text).trim());
    if (!d || d.app !== "tracker-lines" || !d.leagues || typeof d.leagues !== "object") throw new Error("This is not a lines export.");
    const out = {};
    Object.keys(d.leagues).forEach(lg => {
      if (!CFG[lg]) return;
      out[lg] = {};
      Object.keys(d.leagues[lg] || {}).forEach(id => Object.keys(d.leagues[lg][id] || {}).forEach(c => {
        const e = d.leagues[lg][id][c] || {}, line = blank(e.line) ? "" : String(e.line).trim();
        if (line !== "" || e.only) { (out[lg][id] = out[lg][id] || {})[c] = { line, only: !!e.only }; }
      }));
    });
    return out;
  }

  /* Will he start?  NBA: from his games (ESPN gives no lineup before the game, so "expected" is his last 5 games).
     NFL: from ESPN's depth chart. College football: nothing to go on, so blank. */
  function startInfo(league, row) {
    const none = { expected: "", usually: "" }, s = row && row.start;
    if (!s) return none;
    if (league === "nfl") {
      const e = row.avail === "OUT" ? "Out" : !s.depth ? "Not on depth chart" : (s.starter ? "Starter" : "Backup") + " (" + s.depth + ")";
      return { expected: e, usually: "Not tracked" };
    }
    const l5 = s.last5 || [], n5 = l5.length, k5 = l5.reduce((a, b) => a + b, 0), gp = s.gp || 0, gs = s.gs || 0;
    const usually = !gp ? "No games yet" : (gs / gp >= 0.7 ? "Usually starts" : gs / gp <= 0.2 ? "Usually comes off the bench" : "Starts sometimes") + " (" + gs + " of " + gp + ")";
    let e = n5 < 3 ? "Too few games" : (k5 >= 4 ? "Likely starts" : k5 <= 1 ? "Likely bench" : "Toss-up") + " (" + k5 + " of last " + n5 + ")";
    if (row.avail === "OUT") e = "Out";
    return { expected: e, usually };
  }
  const api = { startInfo, setSize, clearLines, exportLines, parseImport, CAP, BACKUPS, CFG, isNum, blank, stats, computeSets, slipLeg, slipSummary, pctText, safetyPct };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else root.PropTools = api;
})(typeof window !== "undefined" ? window : this);
