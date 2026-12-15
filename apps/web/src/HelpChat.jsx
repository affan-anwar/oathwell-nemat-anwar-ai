import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "./api.js";
import Icon from "./Icons.jsx";
import { useApp } from "./state.jsx";

const IDEAS = ["How do I connect WordPress?", "How does approval work?", "How do I add my AI key?", "What can the agents do?"];

export default function HelpChat() {
  const { ws, can } = useApp();
  const [open, setOpen] = useState(false);
  const [msgs, setMsgs] = useState([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState(null);
  const end = useRef(null);
  useEffect(() => { end.current?.scrollIntoView?.({ block: "end" }); }, [msgs, busy, open]);
  useEffect(() => {
    if (!open) return undefined;
    const esc = (e) => e.key === "Escape" && setOpen(false);
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [open]);
  const send = async (q) => {
    const content = (q ?? text).trim();
    if (!content || busy) return;
    const next = [...msgs, { role: "user", content }].slice(-20);
    setMsgs(next); setText(""); setBusy(true); setErr(null);
    try { const r = await api(`/workspaces/${ws.id}/assistant/chat`, { method: "POST", body: { messages: next } }); setMsgs([...next, { role: "assistant", content: r.reply }]); }
    catch (x) { setErr({ status: x.status, message: x.message }); } finally { setBusy(false); }
  };
  return (
    <div className="helpchat">
      {open && (
        <section className="helppanel" role="complementary" aria-label="Chatbot">
          <div className="row between"><b>Chatbot</b><button className="btn sm" onClick={() => { setMsgs([]); setErr(null); setText(""); }}>Refresh</button></div>
          <p className="small mu" style={{ margin: "4px 0 8px" }}>AI chatbot for using this app. It cannot change anything and cannot see your campaigns. Check important answers.</p>
          <div className="helplog" tabIndex={0} role="log" aria-label="Conversation" aria-live="polite">
            {msgs.length === 0 && <div><p className="small">Ask a question, or try one of these:</p>{IDEAS.map((i) => <button key={i} className="btn sm block" style={{ marginBottom: 6 }} onClick={() => send(i)}>{i}</button>)}</div>}
            {msgs.map((m, i) => <div key={i} className={`bubble ${m.role}`}><small className="mu">{m.role === "user" ? "You" : "Chatbot"}</small><div>{m.content}</div></div>)}
            {busy && <div className="bubble assistant" role="status">Thinking…</div>}
            {err && <div className="alert bd" role="alert" style={{ display: "block" }}>{err.status === 503 ? <>The AI is not set up yet. {can("theme.write") ? <>Open <Link to="/owner" onClick={() => setOpen(false)}>Owner Console → AI Providers</Link>, paste your key and press Connect.</> : "Ask the workspace Owner to add an API key in Owner Console."}</> : err.message}</div>}
            <div ref={end} />
          </div>
          <form className="row" onSubmit={(e) => { e.preventDefault(); send(); }}>
            <input aria-label="Your question" value={text} maxLength={2000} onChange={(e) => setText(e.target.value)} placeholder="Type your question" style={{ flex: 1 }} />
            <button className="btn primary" disabled={busy || !text.trim()}>Send</button>
          </form>
        </section>)}
      <button className="helpbtn" aria-expanded={open} onClick={() => setOpen(!open)}><Icon n="spark" />Chatbot</button>
    </div>
  );
}
