(function(){
"use strict";
const LEAGUE=document.body.dataset.league;
const BASE="data/"+LEAGUE+"/";
const FIRST=["upcoming_players","upcoming_games","@lines","@sets","@slip","dashboard"];
const NAMES={upcoming_players:"Upcoming Players",upcoming_games:"Upcoming Games",qb_receiver_connections:"QB-Receiver Connections",
  player_vs_opponent:"Player vs Opponent",with_without_teammate:"With/Without Teammate",player_game_log:"Player Game Log",
  "@lines":"Lines","@sets":"Sets","@slip":"Slip Checker"};
const GREEN_TABLES=new Set(LEAGUE==="nba"||LEAGUE==="cbb"?["players"]:["passing","rushing","receiving","combo"]);
const PAGE=200;
const $=s=>document.querySelector(s);
const el=(t,c,x)=>{const e=document.createElement(t);if(c)e.className=c;if(x!=null)e.textContent=x;return e};
const cache={};
let tabs=[],current=null;

async function getJSON(f){if(!cache[f]){const r=await fetch(BASE+f,{cache:"no-cache"});if(!r.ok)throw new Error(f+" "+r.status);cache[f]=await r.json()}return cache[f]}
const pretty=n=>NAMES[n]||n.replace(/_/g," ").replace(/\b\w/g,c=>c.toUpperCase());

async function init(){
  try{
    const [index,meta]=await Promise.all([getJSON("index.json"),getJSON("meta.json")]);
    const m=meta.meta||{};
    const info=$("#info");
    info.textContent="Data as of "+(m.updated||"unknown")+" · "+(m.games!=null?m.games+" games logged":"");
    if(meta.status==="sheet_skipped"&&false){}
    if(m.upcoming_note){const d=el("details"),s=el("summary","","Upcoming note");d.append(s,el("div","note",m.upcoming_note));info.append(d)}
    const have=new Set(index.map(t=>t.name));
    const order=FIRST.filter(n=>n[0]==="@"?LEAGUE!=="cbb":have.has(n));   // college basketball has tables only: no Lines/Sets/Slip
    const rest=index.map(t=>t.name).filter(n=>!FIRST.includes(n));
    tabs=[...order,...rest];
    const nav=$("#tabs");
    tabs.forEach(n=>{const b=el("button","",pretty(n));b.dataset.t=n;b.onclick=()=>show(n);nav.append(b)});
    const want=decodeURIComponent(location.hash.slice(1));
    show(tabs.includes(want)?want:tabs[0]);
  }catch(e){$("#view").replaceChildren(el("div","msg","Could not load data: "+e.message))}
}

function show(name){
  current=name;history.replaceState(null,"","#"+encodeURIComponent(name));
  document.querySelectorAll("#tabs button").forEach(b=>b.classList.toggle("on",b.dataset.t===name));
  const v=$("#view");v.replaceChildren(el("div","msg","Loading…"));
  if(name[0]==="@"){
    const kind={"@lines":"lines","@sets":"sets","@slip":"slip"}[name];
    getJSON("prop_data.json").then(p=>{if(current===name)window.ToolsUI.render(v,LEAGUE,kind,p)})
      .catch(e=>v.replaceChildren(el("div","msg","Could not load player data: "+e.message)));
    return}
  if(name==="upcoming_players"&&LEAGUE!=="cfb"){   // add the "will he start" columns from prop_data.json (if that file is missing the page still works)
    Promise.all([getJSON(name+".json"),getJSON("prop_data.json").catch(()=>null)]).then(([d,p])=>{if(current===name)renderTable(v,name,withStarts(d,p))})
      .catch(e=>v.replaceChildren(el("div","msg","Could not load "+name+": "+e.message)));
    return}
  getJSON(name+".json").then(d=>{if(current===name)renderTable(v,name,d)}).catch(e=>v.replaceChildren(el("div","msg","Could not load "+name+": "+e.message)));
}

function withStarts(d,p){
  if(!p||!window.PropTools||!window.PropTools.startInfo)return d;
  const iP=d.columns.indexOf("Player"),iT=d.columns.indexOf("Team");if(iP<0||iT<0)return d;
  const by={};p.rows.forEach(r=>by[r.player+"|"+r.team]=r);
  return{columns:d.columns.concat(["Expected to start","Usually starts"]),rows:d.rows.map(r=>{
    const row=by[r[iP]+"|"+r[iT]],s=row?window.PropTools.startInfo(LEAGUE,row):{expected:"",usually:""};
    return r.concat([s.expected||"N/A",s.usually||"N/A"])})};
}

function cmp(a,b){
  const ea=a===""||a==="N/A"||a==null,eb=b===""||b==="N/A"||b==null;
  if(ea||eb)return ea&&eb?0:ea?1:-1;   // blanks always last (handled again for desc below)
  if(typeof a==="number"&&typeof b==="number")return a-b;
  return String(a).localeCompare(String(b),undefined,{numeric:true});
}

function renderTable(root,name,data){
  const cols=data.columns,rows=data.rows;
  const isKV=name==="dashboard"||name==="league_totals"||name==="weekly_totals"&&false;
  const iPlayer=cols.indexOf("Player"),pin=iPlayer>=0?iPlayer:0;
  const iDay=cols.indexOf("Day"),isUP=name==="upcoming_players";
  const iNote=cols.indexOf("Data Note");
  const greenCols=GREEN_TABLES.has(name)?cols.map((c,i)=>/consistency/i.test(c)?i:-1).filter(i=>i>=0):[];
  const dayIdx={};if(isUP&&iDay>=0)rows.forEach(r=>{if(!(r[iDay] in dayIdx))dayIdx[r[iDay]]=Object.keys(dayIdx).length});
  const hay=rows.map(r=>r.join(" ").toLowerCase());
  let order=rows.map((_,i)=>i),shown=PAGE,sortCol=-1,sortDir=1,q="";

  const bar=el("div","bar"),inp=el("input");inp.type="search";inp.placeholder="Search "+pretty(name)+"…";inp.setAttribute("aria-label","Search rows");
  const count=el("span","count");bar.append(inp,count);
  const wrap=el("div","wrap"),table=el("table"),thead=el("thead"),tbody=el("tbody");
  if(isKV)table.className="kv";
  const htr=el("tr");
  cols.forEach((c,i)=>{const th=el("th","",c||" ");if(i===pin)th.classList.add("pin");const ar=el("span","ar","");th.append(ar);
    th.onclick=()=>{if(sortCol===i)sortDir=-sortDir;else{sortCol=i;sortDir=1}apply()};htr.append(th)});
  thead.append(htr);table.append(thead,tbody);wrap.append(table);
  const more=el("button","more","Show more");more.onclick=()=>{shown+=PAGE;draw()};
  root.replaceChildren(bar,wrap,more);

  function apply(){
    const t=q.trim().toLowerCase();
    order=[];for(let i=0;i<rows.length;i++)if(!t||hay[i].includes(t))order.push(i);
    if(sortCol>=0)order.sort((x,y)=>{const a=rows[x][sortCol],b=rows[y][sortCol];
      const ea=a===""||a==="N/A",eb=b===""||b==="N/A";if(ea||eb)return ea&&eb?0:ea?1:-1;return cmp(a,b)*sortDir});
    shown=PAGE;draw();
    htr.querySelectorAll(".ar").forEach((s,i)=>s.textContent=i===sortCol?(sortDir>0?"▲":"▼"):"");
  }
  function draw(){
    const frag=document.createDocumentFragment();
    order.slice(0,shown).forEach(ri=>{
      const r=rows[ri],tr=el("tr");
      if(isUP){if(iDay>=0)tr.className="b"+(dayIdx[r[iDay]]%2);if(r[cols.indexOf("Player")]==="No valid players")tr.className="nvp"}
      const low=iNote>=0&&/LOW SAMPLE/.test(String(r[iNote]));
      r.forEach((v,i)=>{
        const td=el("td","",v);
        if(typeof v==="number")td.className="num";
        else if(typeof v==="string"&&v.length>45)td.className="long";
        if(i===pin)td.classList.add("pin");
        if(!low&&typeof v==="number"&&v>=80&&greenCols.includes(i))td.classList.add("hi");
        tr.append(td)});
      frag.append(tr)});
    tbody.replaceChildren(frag);
    count.textContent=order.length===rows.length?rows.length+" rows":order.length+" of "+rows.length+" rows";
    more.style.display=order.length>shown?"":"none";
  }
  let timer;inp.oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>{q=inp.value;apply()},120)};
  apply();
}
let loadedAt=null;
async function latest(){const r=await fetch(BASE+"meta.json",{cache:"no-store"});return r.ok?((await r.json()).meta||{}).updated:null}
latest().then(u=>loadedAt=u).catch(()=>{});
document.addEventListener("visibilitychange",()=>{
  if(document.visibilityState!=="visible"||!loadedAt)return;
  latest().then(u=>{if(u&&u!==loadedAt)location.reload()}).catch(()=>{});
});
init();
})();
