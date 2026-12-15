import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import { useApp } from "../state.jsx";
import { Badge, Confirm, Empty, ErrorBox, Skeleton, fmt, useAsync } from "../ui.jsx";

const GOAL_KIND = { PLANNING: "wn", RUNNING: "wn", AWAITING_REVIEW: "ok", COMPLETED: "ok", FAILED: "bd", CANCELLED: "" };
const TASK_KIND = { SUCCEEDED: "ok", RUNNING: "wn", PENDING: "wn", BLOCKED: "", FAILED: "bd", CANCELLED: "" };
const ACTIVE = ["PLANNING", "RUNNING"];
const nice = (s) => s.toLowerCase().replaceAll("_", " ");

function describe(m) {
  const c = m.content || {};
  if (m.kind === "goal") return `Goal received: “${(c.goal || "").slice(0, 120)}”`;
  if (m.kind === "instruction") return `${m.sender} asked the ${m.recipient} agent: ${c.title || "start work"}`;
  if (m.kind === "result") return `${m.sender} finished (attempt ${c.attempt}). ${Object.entries(c.summary || {}).slice(0, 3).map(([k, v]) => `${k}: ${v}`).join(", ")}`;
  if (m.kind === "error") return `${m.sender} failed (attempt ${c.attempt}): ${c.error}${c.retryable ? " . It can be retried" : ""}`;
  return `${m.sender}: ${c.decision || "decision"}${c.reason ? `. ${c.reason}` : ""}${c.in_seconds ? ` in ${c.in_seconds}s` : ""}`;
}

function GoalDetail({ ws, id, can, user, reloadAll }) {
  const { toast } = useApp();
  const b = `/workspaces/${ws.id}/agents`;
  const { data: g, error, loading, reload } = useAsync(() => api(`${b}/goals/${id}`), [id]);
  const [ask, setAsk] = useState(false);
  const active = g && ACTIVE.includes(g.status);
  useEffect(() => { if (!active) return undefined; const t = setInterval(reload, 3000); return () => clearInterval(t); }, [active, reload]);
  if (loading && !g) return <Skeleton rows={3} />;
  if (error) return <ErrorBox error={error} retry={reload} />;
  const act = async (path, ok) => { try { await api(`${b}${path}`, { method: "POST" }); toast(ok); } catch (x) { toast(x.message, "bd"); } reload(); reloadAll(); };
  const mine = g.created_by === user.id;
  return (
    <section className="card" aria-label="Goal details">
      <div className="row between wrap"><h2>{g.goal.length > 90 ? `${g.goal.slice(0, 90)}…` : g.goal}</h2><Badge kind={GOAL_KIND[g.status]}>{nice(g.status)}</Badge></div>
      {g.error && <div className="alert bd" role="alert">{g.error}</div>}
      {g.status === "AWAITING_REVIEW" && <div className="alert ok" role="status" style={{ display: "block" }}><b>Waiting for a person.</b> {g.summary?.human_gate} <Link to="/content">Review the drafts</Link> and use <Link to="/approvals">Approvals</Link> to publish.</div>}
      <p className="small mu">Tokens used {g.tokens_used.toLocaleString()} of {g.token_budget.toLocaleString()} · {g.progress.done} of {g.progress.total} tasks finished · started {fmt(g.created_at)}</p>
      {g.campaign && <p className="small">Campaign created: <Link to="/campaigns">{g.campaign.name}</Link> ({nice(g.campaign.status)})</p>}
      {g.documents.length > 0 && <div><b className="small">Drafts created</b>{g.documents.map((d) => <div className="li" key={d.id}><Link to={`/content?doc=${d.id}`}>{d.title}</Link><Badge>{d.kind.replace("_", " ")} · {d.status}</Badge></div>)}</div>}
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Tasks, scroll sideways if needed">
        <table className="table2"><thead><tr><th>Agent</th><th>Task</th><th>Status</th><th>Attempts</th><th>Time</th><th>Tokens</th><th><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>{g.task_list.map((t) => (
            <tr key={t.id}><td><b>{t.agent}</b></td><td style={{ whiteSpace: "normal", minWidth: 180 }}>{t.title}{t.error && <div className="small" style={{ color: "var(--bd)" }}>{t.error.slice(0, 160)}</div>}
              {t.depends_on.length > 0 && <div className="small mu">after {t.depends_on.join(", ")}</div>}</td>
              <td><Badge kind={TASK_KIND[t.status]}>{nice(t.status)}</Badge></td><td>{t.attempts}/{t.max_attempts}</td><td>{t.duration_seconds != null ? `${t.duration_seconds}s` : "—"}</td><td>{t.tokens || "—"}</td>
              <td>{can("agents.control") && t.status === "FAILED" && <button className="btn sm" onClick={() => act(`/tasks/${t.id}/retry`, "Retry scheduled")}>Retry</button>}
                {can("agents.control") && ["PENDING", "BLOCKED"].includes(t.status) && <button className="btn sm" onClick={() => act(`/tasks/${t.id}/cancel`, "Task cancelled")}>Cancel</button>}</td></tr>))}</tbody></table>
      </div>
      <h3>What the agents said to each other</h3>
      <div className="msgs" tabIndex={0} role="region" aria-label="Agent messages">{g.messages.length === 0 ? <p className="mu">No messages yet.</p> : g.messages.map((m) => <div key={m.id} className={`msg ${m.kind}`}><small className="mu">{fmt(m.created_at)} · {m.kind}</small><div>{describe(m)}</div></div>)}</div>
      {ACTIVE.includes(g.status) && (mine || can("agents.control")) && <div className="row" style={{ marginTop: 10 }}><button className="btn danger-o" onClick={() => setAsk(true)}>Cancel this goal</button></div>}
      {ask && <Confirm title="Cancel this goal?" danger confirmLabel="Cancel goal" onClose={() => setAsk(false)} onConfirm={async () => { await act(`/goals/${g.id}/cancel`, "Goal cancelled"); setAsk(false); }}><p>Waiting tasks are cancelled. A task that is running right now finishes, but its result is discarded. Nothing already created is deleted.</p></Confirm>}
    </section>
  );
}

export default function Workforce() {
  const { ws, can, toast, user } = useApp();
  const b = `/workspaces/${ws.id}/agents`;
  const ov = useAsync(() => api(`${b}/overview`), [ws.id]);
  const gl = useAsync(() => api(`${b}/goals`), [ws.id]);
  const [sel, setSel] = useState(null);
  const [f, setF] = useState({ goal: "", blog: 2, social: 2 });
  const [busy, setBusy] = useState(false);
  const active = (gl.data || []).some((g) => ACTIVE.includes(g.status));
  const reloadAll = () => { ov.reload(); gl.reload(); };
  useEffect(() => { const t = setInterval(reloadAll, active ? 3000 : 15000); return () => clearInterval(t); }, [active, ov.reload, gl.reload]);  // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!sel && gl.data?.length) setSel(gl.data[0].id); }, [gl.data, sel]);
  const submit = async (e) => {
    e.preventDefault(); setBusy(true);
    try { const g = await api(`${b}/goals`, { method: "POST", body: { goal: f.goal, blog_posts: +f.blog, social_posts: +f.social } }); setF({ ...f, goal: "" }); setSel(g.id); toast("Goal sent to the Super Agent"); reloadAll(); }
    catch (x) { toast(x.message, "bd"); } finally { setBusy(false); }
  };
  const toggle = async (a) => { try { await api(`${b}/${a.name}/${a.enabled ? "pause" : "resume"}`, { method: "POST" }); toast(`${a.label} ${a.enabled ? "paused" : "resumed"}`, a.enabled ? "wn" : "ok"); } catch (x) { toast(x.message, "bd"); } ov.reload(); };
  if (ov.error || gl.error) return <ErrorBox error={ov.error || gl.error} retry={reloadAll} />;
  if (!ov.data || !gl.data) return <Skeleton rows={4} />;
  const o = ov.data, w = o.worker;
  return (
    <>
      <section className="card" aria-label="Super Agent Console">
        <h2>Super Agent Console</h2>
        <p className="sub">Give the workforce a marketing goal. The Super Agent plans it, hands tasks to nine specialists and checks every result. Drafts stop at human review: nothing is published without your approval.</p>
        <div className="row wrap" style={{ marginBottom: 10 }}>
          <span className={`pill ${w.alive ? "ok" : "wn"}`}>Worker: {w.alive ? "running" : "not running"}</span>
          <span className="small mu">{w.alive ? `last heartbeat ${w.agents_beat_age_seconds}s ago` : "Tasks wait in the queue until the worker is started (see Setup)."}</span>
          <span className="small">Queue: {o.queue.pending} waiting, {o.queue.blocked} blocked, {o.queue.running} running, {o.queue.failed} failed</span>
          {o.paused && <span className="badge wn">Workspace paused: no agent will run</span>}
        </div>
        {can("goal.submit") ? (
          <form className="form" onSubmit={submit}>
            <label className="field"><span>Marketing goal</span><textarea required minLength={10} maxLength={2000} value={f.goal} onChange={(e) => setF({ ...f, goal: e.target.value })} placeholder="Launch our new running shoe range and build awareness among local runners" /></label>
            <div className="row wrap">
              <label className="field"><span>Blog posts</span><select value={f.blog} onChange={(e) => setF({ ...f, blog: e.target.value })}>{[1, 2, 3].map((n) => <option key={n}>{n}</option>)}</select></label>
              <label className="field"><span>Social posts</span><select value={f.social} onChange={(e) => setF({ ...f, social: e.target.value })}>{[0, 1, 2, 3].map((n) => <option key={n}>{n}</option>)}</select></label>
              <button className="btn primary" disabled={busy || f.goal.trim().length < 10}>{busy ? "Sending…" : "Send to the Super Agent"}</button>
            </div>
          </form>
        ) : <p className="mu small">Your role can watch the workforce but cannot send it goals.</p>}
      </section>

      <section className="card" aria-label="Agents">
        <h2>The workforce</h2>
        <div className="wf-agents">{o.agents.map((a) => (
          <div className="wf-agent" key={a.name}>
            <div className="row between"><b>{a.label}</b>
              {can("automation.pause") ? <button className="toggle" role="switch" aria-checked={a.enabled} aria-label={`${a.label} enabled`} onClick={() => toggle(a)} /> : <Badge kind={a.enabled ? "ok" : "wn"}>{a.enabled ? "on" : "paused"}</Badge>}</div>
            <p className="small mu" style={{ margin: "4px 0" }}>{a.responsibility}</p>
            <div className="small">{a.running ? <span className="pill wn">Working: {a.running.title}</span> : <span className="mu">Idle</span>}</div>
            <div className="small mu">Tools: {a.tools.length ? a.tools.join(", ") : "none (reads and thinks only)"}</div>
            <div className="small">Done {a.counts.SUCCEEDED || 0} · failed {a.counts.FAILED || 0} · retries {a.retries} · tokens {a.tokens.toLocaleString()}</div>
            {a.last_error && <div className="small" style={{ color: "var(--bd)" }}>Last error: {a.last_error.error?.slice(0, 120)}</div>}
          </div>))}</div>
      </section>

      <div className="grid2">
        <section className="card" aria-label="Goals"><h2>Goals</h2>
          {gl.data.length === 0 ? <Empty title="No goals yet">Send the first goal above and watch the agents work.</Empty> : gl.data.map((g) => (
            <button key={g.id} className={`goalrow ${sel === g.id ? "on" : ""}`} onClick={() => setSel(g.id)} aria-pressed={sel === g.id}>
              <span><b>{g.goal.length > 70 ? `${g.goal.slice(0, 70)}…` : g.goal}</b><small className="mu"> {fmt(g.created_at)}</small></span>
              <span className="row"><span className="prog" role="progressbar" aria-label="Goal progress" aria-valuenow={g.progress.total ? Math.round((g.progress.done / g.progress.total) * 100) : 0} aria-valuemin={0} aria-valuemax={100} style={{ width: 80 }}><i style={{ width: `${g.progress.total ? (g.progress.done / g.progress.total) * 100 : 0}%` }} /></span><Badge kind={GOAL_KIND[g.status]}>{nice(g.status)}</Badge></span>
            </button>))}
        </section>
        {sel ? <GoalDetail key={sel} ws={ws} id={sel} can={can} user={user} reloadAll={reloadAll} /> : <section className="card"><Empty title="Select a goal">Its tasks, results and messages appear here.</Empty></section>}
      </div>
    </>
  );
}
