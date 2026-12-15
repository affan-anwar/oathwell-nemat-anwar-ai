import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import { HIJRI, MONTHS, daysIn, hijriOf, monthCells } from "../hijri.js";
import { useApp } from "../state.jsx";
import { Badge, ErrorBox, Modal, PageHeader, Skeleton, fmt, useAsync } from "../ui.jsx";

const now = new Date();
const pad = (n) => String(n).padStart(2, "0");
const local = (s) => new Date(s + "Z"); // the API sends UTC without a zone suffix
const iso = (y, m, d) => `${y}-${pad(m + 1)}-${pad(d)}`;
const TODAY = iso(now.getFullYear(), now.getMonth(), now.getDate());
const day = (s) => new Date(`${s}T00:00:00`);
const longDate = (s) => day(s).toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
const shortDate = (s) => day(s).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
const inDays = (s) => Math.round((day(s) - day(TODAY)) / 86400000);

export default function Calendar() {
  const { ws } = useApp();
  const [y, setY] = useState(now.getFullYear()); const [m, setM] = useState(now.getMonth());
  const [view, setView] = useState("month");
  const [off, setOff] = useState([]); const [q, setQ] = useState(""); const [conf, setConf] = useState("all");
  const [sel, setSel] = useState(null); const [dayList, setDayList] = useState(null);
  const step = (n) => { const i = y * 12 + m + n; if (i < 570 * 12 || i > 2099 * 12 + 11) return; setY(Math.floor(i / 12)); setM(i % 12); };
  const start = `${y}-${pad(m + 1)}-01`, end = `${y}-${pad(m + 1)}-${pad(daysIn(y, m))}`;
  const { data, error } = useAsync(() => (y >= 1970 && y <= 2100 ? api(`/workspaces/${ws.id}/calendar?start=${start}&end=${end}`) : Promise.resolve({ scheduled: [], campaigns: [] })), [ws.id, y, m]);
  const fest = useAsync(() => (y >= 1900 ? api(`/workspaces/${ws.id}/festivals?year=${y}`) : Promise.resolve(null)), [ws.id, y]);
  const nextYear = Math.min(now.getFullYear() + 1, 2099);
  const up = useAsync(() => Promise.all([api(`/workspaces/${ws.id}/festivals?year=${now.getFullYear()}`), nextYear !== now.getFullYear() ? api(`/workspaces/${ws.id}/festivals?year=${nextYear}`) : Promise.resolve({ events: [] })]).then(([a, b]) => [...a.events, ...b.events]), [ws.id]);

  const catList = fest.data?.categories || [];
  const keep = (e) => !off.includes(e.category) && (conf === "all" || e.confidence === "confirmed")
    && (!q.trim() || `${e.name} ${e.religion} ${e.description} ${e.region}`.toLowerCase().includes(q.trim().toLowerCase()));
  const shown = (fest.data?.events || []).filter(keep);
  const byDate = {};
  shown.forEach((e) => (byDate[e.date] ||= []).push(e));
  const cells = monthCells(y, m);
  const a = hijriOf(y, m, 1);
  const bySched = {};
  (data?.scheduled || []).forEach((s) => { const d = local(s.scheduled_at); if (d.getFullYear() === y && d.getMonth() === m) (bySched[d.getDate()] ||= []).push(s); });
  const isToday = (d) => y === now.getFullYear() && m === now.getMonth() && d === now.getDate();
  const upcoming = (up.data || []).filter((e) => e.date >= TODAY && keep(e)).slice(0, 8);
  const toggle = (id) => setOff((o) => (o.includes(id) ? o.filter((x) => x !== id) : [...o, id]));
  const cname = (id) => catList.find((c) => c.id === id)?.label || id;

  return (
    <>
      <PageHeader title="Occasions calendar" sub="Festivals and occasions from every tradition, plus your own schedules. Gregorian and Hijri dates" />
      {error && <div className="alert bd" role="alert">{error.message}</div>}
      <section className="card" aria-label="Festival filters">
        <div className="row wrap" style={{ marginBottom: 10 }}>
          <input type="search" aria-label="Search festivals" placeholder="Search festivals" value={q} onChange={(e) => setQ(e.target.value)} style={{ maxWidth: 260 }} />
          <label className="row small" style={{ gap: 6 }}>Dates<select aria-label="Date status" value={conf} onChange={(e) => setConf(e.target.value)}><option value="all">All dates</option><option value="confirmed">Confirmed dates only</option></select></label>
          <div className="seg2" role="group" aria-label="Calendar view" style={{ width: 220, marginLeft: "auto" }}>
            <button className={view === "month" ? "on" : ""} aria-pressed={view === "month"} onClick={() => setView("month")}>Month</button>
            <button className={view === "list" ? "on" : ""} aria-pressed={view === "list"} onClick={() => setView("list")}>List</button>
          </div>
        </div>
        <div className="row wrap" role="group" aria-label="Filter by category">
          {catList.map((c) => <button key={c.id} className={`catchip cat-${c.id}`} aria-pressed={!off.includes(c.id)} onClick={() => toggle(c.id)}><i />{c.label}</button>)}
          {catList.length > 0 && <span className="small mu">Click a category to hide or show it</span>}
        </div>
      </section>

      <div className="card">
        <div className="row wrap" style={{ marginBottom: 12 }}>
          <button className="btn" aria-label="Previous month" onClick={() => step(-1)}>‹</button>
          <select aria-label="Month" value={m} onChange={(e) => setM(+e.target.value)}>{MONTHS.map((n, i) => <option key={n} value={i}>{n}</option>)}</select>
          <select aria-label="Year" value={y} onChange={(e) => setY(+e.target.value)}>{Array.from({ length: 1530 }, (_, i) => 570 + i).map((v) => <option key={v}>{v}</option>)}</select>
          <button className="btn" aria-label="Next month" onClick={() => step(1)}>›</button>
          <button className="btn" onClick={() => { setY(now.getFullYear()); setM(now.getMonth()); }}>Today</button>
          <span className="mu">{a ? `${HIJRI[a.m - 1]} ${a.y} AH` : "No Hijri date before 622 CE"}</span>
        </div>
        {y < 1900 && <p className="small mu">Festival dates are available from 1900 to 2099. The Gregorian and Hijri dates below still work for earlier years.</p>}
        {fest.error && <ErrorBox error={fest.error} retry={fest.reload} />}
        {fest.loading && !fest.data && y >= 1900 && <Skeleton rows={2} />}
        {view === "month" ? (
          <div className="cal">{["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map((d) => <div className="wh" key={d}>{d}</div>)}
            {cells.map((c, i) => {
              if (!c) return <div key={i} />;
              const evs = byDate[iso(y, m, c.d)] || [];
              return (
                <div key={i} className={`cd ${isToday(c.d) ? "today" : ""}`}><b>{c.d}</b>{c.h && <small className="mu">{c.h.d === 1 ? HIJRI[c.h.m - 1].split(" ")[0] : c.h.d}</small>}
                  {evs.slice(0, 2).map((e) => <button key={e.id} className={`fest cat-${e.category}`} onClick={() => setSel(e)} title={e.confidence === "estimated" ? `${e.name} (estimated date)` : e.name}>{e.name}</button>)}
                  {evs.length > 2 && <button className="fest more" onClick={() => setDayList({ date: iso(y, m, c.d), events: evs })}>+{evs.length - 2} more</button>}
                  {(bySched[c.d] || []).map((s) => <span key={s.id} className="sched" title={s.title}>{pad(local(s.scheduled_at).getHours())}:{pad(local(s.scheduled_at).getMinutes())} {s.title}</span>)}</div>
              );
            })}</div>
        ) : (
          <div aria-label={`All festivals in ${y}`}>
            {shown.length === 0 ? <p className="mu">{fest.data ? "No festivals match your filters." : "No festival data for this year."}</p> :
              MONTHS.map((mn, mi) => { const list = shown.filter((e) => +e.date.slice(5, 7) - 1 === mi); return list.length === 0 ? null : (
                <section key={mn}><h3>{mn} {y}</h3>
                  {list.map((e) => <button key={e.id} className="goalrow" onClick={() => setSel(e)}>
                    <span><b>{e.name}</b><small className="mu"> {shortDate(e.date)}{e.end_date ? ` to ${shortDate(e.end_date)}` : ""}</small></span>
                    <span className="row"><span className={`fest cat-${e.category}`} style={{ width: "auto" }}>{cname(e.category)}</span><Badge kind={e.confidence === "confirmed" ? "ok" : "wn"}>{e.confidence}</Badge></span></button>)}
                </section>); })}
          </div>
        )}
        <details style={{ marginTop: 12 }}><summary className="small">About these dates</summary>
          <div className="small mu">{fest.data?.coverage?.note}
            <ul>{Object.entries(fest.data?.coverage?.legend || {}).map(([k, v]) => <li key={k}><b>{k}:</b> {v}</li>)}</ul>
            {(fest.data?.not_included || []).length > 0 && <p><b>Not included:</b> {fest.data.not_included.map((n) => `${n.name} (${n.reason})`).join(" ")}</p>}</div></details>
      </div>

      <div className="grid2">
        <section className="card" aria-label="Upcoming festivals"><h2>Upcoming festivals</h2>
          {up.error ? <p className="mu">Could not load upcoming festivals.</p> : !up.data ? <Skeleton rows={2} /> : upcoming.length === 0 ? <p className="mu">No upcoming festivals match your filters.</p> :
            upcoming.map((e) => <button key={e.id} className="goalrow" onClick={() => setSel(e)}><span><b>{e.name}</b><small className="mu"> {shortDate(e.date)}</small></span><span className="small mu">{inDays(e.date) === 0 ? "today" : `in ${inDays(e.date)} days`}{e.confidence === "estimated" ? " (est.)" : ""}</span></button>)}</section>
        <div className="grid" style={{ display: "grid", gap: 16 }}>
          <div className="card"><h2>Scheduled this month</h2>
            {(data?.scheduled || []).length === 0 ? <p className="mu">Nothing scheduled. Schedule a blog post when you request its approval.</p> :
              data.scheduled.map((s) => <div className="li" key={s.id}><span>{s.title}<small className="mu"> {fmt(s.scheduled_at)} · {s.destination}</small>{s.block_reason && <small className="mu"> Waiting: {s.block_reason}</small>}</span><Badge>{s.execution_status || s.status}</Badge></div>)}</div>
          <div className="card"><h2>Campaigns this month</h2>
            {(data?.campaigns || []).length === 0 ? <p className="mu">No campaign dates fall in this month.</p> :
              data.campaigns.map((c) => <div className="li" key={c.id}><span>{c.name}<small className="mu"> {c.start_date} → {c.end_date || "open"}</small></span><Badge>{c.status}</Badge></div>)}</div>
        </div>
      </div>

      {sel && <Modal title={sel.name} onClose={() => setSel(null)}>
        <p><b>{longDate(sel.date)}</b>{sel.end_date && <> to <b>{longDate(sel.end_date)}</b></>}</p>
        <div className="row wrap"><span className={`fest cat-${sel.category}`} style={{ width: "auto" }}>{cname(sel.category)}</span><Badge kind={sel.confidence === "confirmed" ? "ok" : "wn"}>{sel.confidence === "confirmed" ? "Confirmed date" : "Estimated date"}</Badge></div>
        <p>{sel.description}</p>
        <p className="small"><b>Region:</b> {sel.region}<br /><b>Tradition:</b> {sel.religion}<br /><b>Source:</b> {sel.source}</p>
        {sel.note && <p className="small mu" role="note">{sel.note}</p>}
        <div className="row wrap"><Link className="btn primary sm" to="/campaigns?new=1" onClick={() => setSel(null)}>Create a campaign</Link><Link className="btn sm" to="/content?focus=generate" onClick={() => setSel(null)}>Generate content</Link></div>
      </Modal>}
      {dayList && <Modal title={longDate(dayList.date)} onClose={() => setDayList(null)}>
        {dayList.events.map((e) => <button key={e.id} className="goalrow" onClick={() => { setDayList(null); setSel(e); }}><b>{e.name}</b><span className="small mu">{cname(e.category)}</span></button>)}</Modal>}
    </>
  );
}
