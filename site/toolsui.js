/* Screens for Lines, Sets and Slip Checker. Logic lives in proptools.js. Everything is kept in this browser (localStorage). */
(function () {
"use strict";
const PT = window.PropTools;
const el = (t, c, x) => { const e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; };
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch (e) { return false; } }
};
const SZ = lg => "tracker.setsize." + lg;
const LK = lg => "tracker.lines." + lg, SK = lg => "tracker.slip." + lg;
const LEAGUES = ["nba", "nfl", "cfb"];
const allLines = () => { const o = {}; LEAGUES.forEach(l => o[l] = store.get(LK(l), {})); return o; };

function table(headers, rows, opts) {
  opts = opts || {};
  const wrap = el("div", "wrap free"), t = el("table"), th = el("thead"), hr = el("tr");
  headers.forEach((h, i) => { const c = el("th", i === 1 ? "pin" : "", h); c.style.cursor = "default"; hr.append(c); });
  th.append(hr); const tb = el("tbody");
  rows.forEach(r => { const tr = el("tr"); r.forEach((v, i) => { const td = el("td", (String(v).length > 45 ? "long" : "") + (i === 1 ? " pin" : ""), v); tr.append(td); }); tb.append(tr); });
  t.append(th, tb); wrap.append(t); return wrap;
}

/* ---------------- Lines ---------------- */
function renderLines(root, lg, prop) {
  const cats = prop.cats.map(c => c[0]); let lines = store.get(LK(lg), {});
  const save = () => { if (!store.set(LK(lg), lines)) alert("This browser would not save your lines (private mode?)."); };
  let q = "", onlyFilled = false, shown = 40;
  const bar = el("div", "bar"), inp = el("input"); inp.type = "search"; inp.placeholder = "Search player or team…"; inp.setAttribute("aria-label", "Search players");
  const lab = el("label", "chk"), fil = el("input"); fil.type = "checkbox"; lab.append(fil, document.createTextNode(" Only players with lines"));
  const cnt = el("span", "count"); bar.append(inp, lab, cnt);
  const bar2 = el("div", "bar");
  const bClear = el("button", "btn", "Clear all lines"), bExp = el("button", "btn", "Export my lines"), bImp = el("button", "btn", "Import my lines");
  bar2.append(bClear, bExp, bImp);
  const panel = el("div", "panel"); panel.hidden = true;
  const list = el("div", "plist"), more = el("button", "more", "Show more");
  root.replaceChildren(bar, bar2, panel, list, more);

  const setSz = () => store.get(SZ(lg), null);
  let badges = {}, bt;
  function refresh() {                                    // re-score everything after a change and update the badges on screen
    const res = PT.computeSets(prop, lines, lg, setSz());
    Object.keys(badges).forEach(key => {
      const [id, c] = key.split("|"), b = badges[key], det = res.detail[id] && res.detail[id][c], mem = res.member[id] && res.member[id][c];
      b.className = "bd"; b.textContent = "";
      if (!det) return;
      if (det.safety == null) { b.classList.add("no"); b.textContent = "Not rated: " + (det.why === "Too low" ? "too weak to pick" : det.why.toLowerCase()); return; }
      const where = mem ? mem.join(" + ") : "Not in a set";
      if (mem) b.classList.add(mem[0].startsWith("Set 1") ? "s1" : mem[0].startsWith("Set 2") ? "s2" : "s3");
      b.textContent = where + " · " + det.side + " · Safety " + det.safety;
    });
    Object.keys(tagsEls).forEach(id => {
      const m = res.member[id], parts = m ? Object.keys(m).map(c => c + ": " + m[c].join(" + ")) : [];
      tagsEls[id].textContent = parts.length ? "In: " + parts.join("; ") : "";
    });
  }
  const later = () => { clearTimeout(bt); bt = setTimeout(refresh, 250); };
  let tagsEls = {};
  const filled = id => lines[id] && Object.keys(lines[id]).some(c => !PT.blank(lines[id][c].line));
  function setEntry(id, c, patch) {
    const e = (lines[id] = lines[id] || {}); const cur = e[c] || { line: "", only: false };
    e[c] = Object.assign(cur, patch);
    if (PT.blank(e[c].line) && !e[c].only) delete e[c];
    if (!Object.keys(e).length) delete lines[id];
    save(); updateCount(); later();
  }
  function card(r) {
    const d = el("div", "pcard"); d.dataset.id = r.id;
    const h = el("div", "phead"); h.append(el("b", "", r.player + " (" + r.team + ")"));
    if (r.status) h.append(el("span", "st" + (r.avail === "OUT" ? " out" : r.avail === "Q" ? " q" : ""), r.status));
    if (r.next) h.append(el("span", "nx", "Next: " + r.next));
    d.append(h);
    const tg = el("div", "tags"); tagsEls[r.id] = tg; d.append(tg);
    const g = el("div", "cgrid");
    cats.forEach((c, k) => {
      const cur = (lines[r.id] && lines[r.id][c]) || { line: "", only: false };
      const cell = el("div", "cell" + ((r.blocks[k] || []).length ? "" : " nodata"));
      const l = el("label", "", c); const i = el("input"); i.type = "text"; i.inputMode = "decimal"; i.value = cur.line; i.placeholder = "line";
      i.setAttribute("aria-label", r.player + " " + c + " line");
      i.oninput = () => setEntry(r.id, c, { line: i.value });
      const ol = el("label", "chk small"), oc = el("input"); oc.type = "checkbox"; oc.checked = !!cur.only;
      oc.onchange = () => setEntry(r.id, c, { only: oc.checked });
      ol.append(oc, document.createTextNode(" Over only"));
      const bd = el("span", "bd"); badges[r.id + "|" + c] = bd;
      cell.append(l, i, ol, bd); g.append(cell);
    });
    d.append(g); return d;
  }
  function updateCount() { cnt.textContent = Object.keys(lines).filter(filled).length + " players with lines"; }
  function draw() {
    const t = q.trim().toLowerCase();
    const rows = prop.rows.filter(r => (!t || (r.player + " " + r.team).toLowerCase().includes(t)) && (!onlyFilled || filled(r.id)));
    const frag = document.createDocumentFragment(); let team = null; badges = {}; tagsEls = {};
    rows.slice(0, shown).forEach(r => { if (r.team !== team) { team = r.team; frag.append(el("div", "team", team)); } frag.append(card(r)); });
    if (!rows.length) frag.append(el("div", "msg", "No players match."));
    list.replaceChildren(frag); more.style.display = rows.length > shown ? "" : "none";
    updateCount(); refresh();
  }
  let tm; inp.oninput = () => { clearTimeout(tm); tm = setTimeout(() => { q = inp.value; shown = 40; draw(); }, 150); };
  fil.onchange = () => { onlyFilled = fil.checked; shown = 40; draw(); };
  more.onclick = () => { shown += 40; draw(); };
  bClear.onclick = () => {
    if (!confirm("Erase every line number for this league? Your Over Only boxes stay as they are.")) return;
    lines = PT.clearLines(lines); save(); draw();
  };
  function openPanel(kind) {
    panel.hidden = false; panel.replaceChildren();
    const ta = el("textarea"); ta.rows = 8; ta.spellcheck = false; panel.append(ta);
    const row = el("div", "bar");
    if (kind === "export") {
      ta.value = PT.exportLines(allLines()); ta.readOnly = true;
      const cp = el("button", "btn", "Copy"), dl = el("button", "btn", "Download file"), x = el("button", "btn", "Close");
      cp.onclick = () => { ta.select(); (navigator.clipboard ? navigator.clipboard.writeText(ta.value) : Promise.reject()).then(() => cp.textContent = "Copied", () => { document.execCommand("copy"); cp.textContent = "Copied"; }); };
      dl.onclick = () => { const a = el("a"); a.href = URL.createObjectURL(new Blob([ta.value], { type: "application/json" })); a.download = "my-lines.json"; a.click(); };
      x.onclick = () => panel.hidden = true; row.append(cp, dl, x);
      panel.prepend(el("div", "hint", "Covers all three leagues. Copy this text (or download it) and use Import on your other device."));
    } else {
      ta.placeholder = "Paste the exported text here, or choose a file";
      const f = el("input"); f.type = "file"; f.accept = ".json,.txt,application/json,text/plain";
      f.onchange = () => { if (f.files[0]) f.files[0].text().then(t => ta.value = t); };
      const ap = el("button", "btn", "Import"), x = el("button", "btn", "Close");
      ap.onclick = () => {
        let got; try { got = PT.parseImport(ta.value); } catch (e) { alert("Could not import: " + e.message); return; }
        const names = Object.keys(got); if (!names.length) { alert("Nothing to import."); return; }
        if (!confirm("Replace the saved lines for: " + names.map(n => n.toUpperCase()).join(", ") + "?")) return;
        names.forEach(n => store.set(LK(n), got[n])); lines = store.get(LK(lg), {}); panel.hidden = true; draw();
      };
      x.onclick = () => panel.hidden = true; row.append(f, ap, x);
      panel.prepend(el("div", "hint", "Importing replaces the saved lines for each league in the file."));
    }
    panel.append(row);
  }
  bExp.onclick = () => openPanel("export"); bImp.onclick = () => openPanel("import");
  draw();
}

/* ---------------- Sets ---------------- */
function renderSets(root, lg, prop) {
  const lines = store.get(LK(lg), {}), MAX = PT.CFG[lg].picks, N = PT.setSize(lg, store.get(SZ(lg), null));
  const res = PT.computeSets(prop, lines, lg, N);
  const byId = {}; prop.rows.forEach(r => byId[r.id] = r);
  const wrap = el("div", "sets");
  const sz = el("div", "size"), sel = el("select"), szl = el("label", "", "Picks in each set: ");
  for (let n = 2; n <= MAX; n++) { const o = el("option", "", n + (n === MAX ? " (max)" : "")); o.value = n; sel.append(o); }
  sel.value = N; szl.append(sel); sz.append(szl);
  sel.onchange = () => { store.set(SZ(lg), Number(sel.value)); renderSets(root, lg, prop); };
  wrap.append(sz);
  wrap.append(el("div", "hint", "Built from the lines you enter on the Lines tab. Data and notes as of " + (prop.stamp || "") + ". Players with lines entered: " + res.nWith + (res.capped ? " (only the first " + PT.CAP + " are weighed)" : "")));
  wrap.append(el("div", "hint", "Left out, listed Out/Doubtful: " + (res.leftOut.length ? res.leftOut.join(", ") : "none")));
  wrap.append(el("div", "hint", "Left out, under 3 games of data or line not a number: " + (res.leftShort.length ? res.leftShort.join(", ") : "none")));
  wrap.append(el("div", "hint", "Rules: no player twice in a set; a player can be in both sets but never in the same category; no Unders on Over Only lines; a blank line is ignored. Safety blends season hit rate (55%) and last-10 hit rate (45%); it is a ranking score, not a probability. Questionable players take a 5-point penalty."));
  wrap.append(el("div", "hint", "Avg = his season average in that category. Floor and Ceiling: a number with no star is the realistic floor/ceiling for his next game (P10/P90 shifted for opponent, home/away, back-to-back, recent form, missing teammates); a number with a star is his plain season P10/P90, shown when no next-game figure exists; a dash means there is not enough data. " + (lg === "nba" ? "NBA lineups are not published ahead of time, so \"expected to start\" is based on his last 5 games." : lg === "nfl" ? "Expected to start comes from ESPN's depth chart; starts per game are not tracked for the NFL." : "College football has no starter data, so those columns stay blank.")));
  const head = ["#", "Player", "Team", "Category", "Pick", "Line", "Avg", "Floor", "Ceiling", "Expected to start", "Usually starts", "Season hits", "Last 10", "Last 5", "Last 10 results (newest first)", "Safety (0-100)", "Status", "Flags", "Context note"];
  const fmt = (v, star) => v == null ? "—" : (Math.round(v * 10) / 10) + (star ? "*" : "");
  const extra = p => {
    const r = byId[p.id], k = prop.cats.findIndex(c => c[0] === p.category), e = r && r.stats && r.stats[k], si = PT.startInfo(lg, r);
    if (!e) return ["—", "—", "—", si.expected || "—", si.usually || "—"];
    const star = e.kind === "p10p90";
    return [fmt(e.avg), fmt(e.lo, star), fmt(e.hi, star), si.expected || "—", si.usually || "—"];
  };
  const rowOf = (p, i, use) => [i + 1, p.player, p.team, p.category, p.side, p.line].concat(extra(p), [p.hits + " of " + p.n, p.hits10 + " of " + p.n10, p.hits5 + " of " + p.n5, p.last10.join(", "), p.safety, p.status, p.flags, p.note]).concat(use ? [p.use] : []);
  const sect = (title, cls, picks, use) => {
    const h = el("h3", "sh " + cls, title); wrap.append(h);
    wrap.append(picks.length ? table(use ? head.concat(["Use in"]) : head, picks.map((p, i) => rowOf(p, i, use))) : el("div", "msg", "No picks yet. Enter lines on the Lines tab."));
  };
  sect("SET 1 (safer) — " + N + " picks", "s1", res.set1);
  sect("SET 2 — " + N + " picks", "s2", res.set2);
  sect("BACKUPS — 'Use in' says which set each can go into without breaking the rules", "s3", res.backups, true);
  root.replaceChildren(wrap);
}

/* ---------------- Slip Checker ---------------- */
function renderSlip(root, lg, prop) {
  const legsN = PT.CFG[lg].legs, cats = prop.cats.map(c => c[0]);
  let state = store.get(SK(lg), []); while (state.length < legsN) state.push({ pid: "", text: "", cat: cats[0], line: "", type: "O/U" }); state = state.slice(0, legsN);
  const save = () => store.set(SK(lg), state);
  const labelOf = r => r.player + " (" + r.team + ")";
  const byId = {}; prop.rows.forEach(r => byId[r.id] = r);
  const top = el("div", "sets");
  top.append(el("div", "hint", "Slip Checker — up to " + legsN + " legs" + (lg === "cfb" ? " (college slips cap at 6)" : "") + ". Type a player's name, pick a category, type the line, and set Type to \"Over only\" if there is no Under. A game landing exactly on the line counts for neither side. Data as of " + (prop.stamp || "") + "."));
  const clr = el("button", "btn", "Clear all legs"); clr.onclick = () => { if (!confirm("Clear every leg?")) return; state = state.map(() => ({ pid: "", text: "", cat: cats[0], line: "", type: "O/U" })); save(); build(); };
  top.append(clr);
  const legsBox = el("div", "legs"), summary = el("div", "summ");
  root.replaceChildren(top, legsBox, summary);
  const results = [];

  function build() {
    legsBox.replaceChildren(); results.length = 0;
    state.forEach((s, i) => {
      const box = el("div", "leg"); box.append(el("b", "", "Leg " + (i + 1)));
      const f = el("div", "legform");
      const pw = el("div", "ac"), pi = el("input"); pi.type = "text"; pi.placeholder = "Player…"; pi.value = s.text; pi.autocomplete = "off"; pi.setAttribute("aria-label", "Leg " + (i + 1) + " player");
      const sug = el("ul", "sug"); sug.hidden = true; pw.append(pi, sug);
      const cs = el("select"); cats.forEach(c => { const o = el("option", "", c); o.value = c; cs.append(o); }); cs.value = s.cat;
      const li = el("input"); li.type = "text"; li.inputMode = "decimal"; li.placeholder = "line"; li.value = s.line; li.className = "lineinp";
      const ts = el("select"); ["O/U", "Over only"].forEach(t => { const o = el("option", "", t); o.value = t; ts.append(o); }); ts.value = s.type;
      f.append(pw, cs, li, ts); const out = el("div", "legout"); box.append(f, out); legsBox.append(box); results[i] = out;
      const pick = r => { s.pid = r.id; s.text = labelOf(r); pi.value = s.text; sug.hidden = true; commit(); };
      pi.oninput = () => {
        s.text = pi.value; const t = pi.value.trim().toLowerCase();
        const exact = prop.rows.filter(r => labelOf(r).toLowerCase() === t);
        s.pid = exact.length === 1 ? exact[0].id : "";
        sug.replaceChildren();
        const m = t ? prop.rows.filter(r => labelOf(r).toLowerCase().includes(t)).slice(0, 8) : [];
        m.forEach(r => { const li_ = el("li", "", labelOf(r)); li_.onmousedown = li_.ontouchstart = ev => { ev.preventDefault(); pick(r); }; sug.append(li_); });
        sug.hidden = !m.length; commit();
      };
      pi.onblur = () => setTimeout(() => sug.hidden = true, 150);
      cs.onchange = () => { s.cat = cs.value; commit(); }; li.oninput = () => { s.line = li.value; commit(); }; ts.onchange = () => { s.type = ts.value; commit(); };
      function commit() { save(); show(i); summ(); }
      show(i);
    });
    summ();
  }
  function leg(i) { const s = state[i]; return PT.slipLeg(prop, s.pid, s.cat, s.line, s.type); }
  function show(i) {
    const out = results[i]; const l = leg(i); out.replaceChildren();
    if (!l) { out.append(el("span", "hint", "Pick a player, a category and a numeric line.")); return; }
    const oo = l.type === "Over only";
    const rows = [
      ["Season over", PT.pctText(l.ov, l.n)], ["Season under", oo ? "n/a" : PT.pctText(l.un, l.n)],
      ["Last 10 over", PT.pctText(l.ov10, l.n10)], ["Last 10 under", oo ? "n/a" : PT.pctText(l.un10, l.n10)],
      ["Last 5 over", l.ov5 + " of " + l.n5], ["Last 5 under", oo ? "n/a" : l.un5 + " of " + l.n5],
      ["Better side", l.better], ["Last 10 results (newest first)", l.last10.join(", ")], ["Status", l.status], ["Flags", l.flags], ["Context note", l.note]
    ];
    const t = el("table", "kvt"); rows.forEach(r => { const tr = el("tr"); tr.append(el("th", "", r[0]), el("td", "", r[1])); t.append(tr); }); out.append(t);
  }
  function summ() {
    const S = PT.slipSummary(state.map((_, i) => leg(i)));
    const rows = [["Legs entered", S.entered], ["Weakest leg (season)", S.weakSeason], ["Weakest leg (last 10)", S.weakLast10],
      ["Legs below usual bar", S.belowBar ? S.belowBar + "  (bar: 60% season and 7 of last 10)" : ""], ["Out or questionable", S.outOrQ]];
    const t = el("table", "kvt"); rows.forEach(r => { const tr = el("tr"); tr.append(el("th", "", r[0]), el("td", "", r[1])); t.append(tr); });
    summary.replaceChildren(el("h3", "sh s3", "Slip summary"), t);
  }
  build();
}

window.ToolsUI = { render(root, lg, kind, prop) { ({ lines: renderLines, sets: renderSets, slip: renderSlip })[kind](root, lg, prop); } };
})();
