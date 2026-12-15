import threading
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agents import orchestrator
from app.agents.registry import AGENTS
from app.api.deps import current_user, require_perm, scoped
from app.core.config import get_settings
from app.db.models import AgentGoal, AgentMemory, AgentMessage, AgentRun, AgentTask, Campaign, ContentDocument, WorkerHeartbeat, Workspace, utcnow
from app.db.session import get_db
from app.services.audit import record

router = APIRouter(prefix="/workspaces/{ws}/agents", tags=["agents"])
_GOAL_GATE = threading.Lock()


class GoalIn(BaseModel):
    goal: str = Field(min_length=10, max_length=2000)
    blog_posts: int = Field(default=2, ge=1, le=3)
    social_posts: int = Field(default=2, ge=0, le=3)
    token_budget: int | None = Field(default=None, ge=2000, le=400000)


def _secs(a, b):
    return round((b - a).total_seconds(), 1) if a and b else None


def goal_out(g, counts=None):
    done = sum(v for k, v in (counts or {}).items() if k in ("SUCCEEDED", "FAILED", "CANCELLED"))
    total = sum((counts or {}).values())
    return {"id": g.id, "goal": g.goal, "status": g.status, "error": g.error, "plan": g.plan, "summary": g.summary, "token_budget": g.token_budget, "tokens_used": g.tokens_used,
            "max_tasks": g.max_tasks, "created_by": g.created_by, "created_at": g.created_at, "finished_at": g.finished_at, "tasks": counts or {}, "progress": {"done": done, "total": total}}


def task_out(t, runs=None, full=False):
    d = {"id": t.id, "step": t.step, "agent": t.agent, "title": t.title, "status": t.status, "critical": t.critical, "priority": t.priority, "depends_on": t.depends_on,
         "attempts": t.attempts, "max_attempts": t.max_attempts, "run_after": t.run_after, "error": t.error, "tokens": t.input_tokens + t.output_tokens,
         "started_at": t.started_at, "finished_at": t.finished_at, "duration_seconds": _secs(t.started_at, t.finished_at), "locked_by": t.locked_by}
    if runs is not None:
        d["runs"] = [{"attempt": r.attempt, "worker": r.worker_id, "status": r.status, "error": r.error, "tokens": r.input_tokens + r.output_tokens, "started_at": r.started_at, "finished_at": r.finished_at} for r in runs]
    if full:
        d["result"] = t.result
    return d


@router.post("/goals", status_code=201)
def submit(ws: str, body: GoalIn, db=Depends(get_db), user=Depends(current_user)):
    """A person submits a goal. Planning and every later step run in the background worker, never in this request."""
    require_perm(db, user, ws, "goal.submit")
    cap = get_settings().agent_max_active_goals
    with _GOAL_GATE:  # check and insert as one step: concurrent submissions cannot all see room
        db.execute(select(Workspace.id).where(Workspace.id == ws).with_for_update())  # PostgreSQL: also serialises other processes until commit
        running = db.scalar(select(func.count()).select_from(AgentGoal).where(AgentGoal.workspace_id == ws, AgentGoal.status.in_(("PLANNING", "RUNNING"))))
        if running >= cap:
            raise HTTPException(409, f"{running} goals are already running (the limit is {cap}). Wait for one to finish or cancel one")
        g = orchestrator.submit_goal(db, ws, user, body.goal, body.blog_posts, body.social_posts, body.token_budget)
    return goal_out(g, {"PENDING": 1})


@router.get("/goals")
def goals(ws: str, limit: int = 30, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "read")
    rows = db.scalars(select(AgentGoal).where(AgentGoal.workspace_id == ws).order_by(AgentGoal.created_at.desc()).limit(min(limit, 100))).all()
    counts = {}
    for gid, st, n in db.execute(select(AgentTask.goal_id, AgentTask.status, func.count()).where(AgentTask.workspace_id == ws, AgentTask.goal_id.in_([g.id for g in rows] or [""])).group_by(AgentTask.goal_id, AgentTask.status)).all():
        counts.setdefault(gid, {})[st] = n
    return [goal_out(g, counts.get(g.id, {})) for g in rows]


@router.get("/goals/{gid}")
def goal_detail(ws: str, gid: str, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "read")
    g = scoped(db, AgentGoal, gid, ws)
    tasks = db.scalars(select(AgentTask).where(AgentTask.goal_id == g.id).order_by(AgentTask.created_at, AgentTask.priority.desc())).all()
    runs = {}
    for r in db.scalars(select(AgentRun).where(AgentRun.task_id.in_([t.id for t in tasks] or [""])).order_by(AgentRun.started_at)):
        runs.setdefault(r.task_id, []).append(r)
    counts = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    msgs = db.scalars(select(AgentMessage).where(AgentMessage.goal_id == g.id).order_by(AgentMessage.created_at).limit(500)).all()
    ids = (g.summary or {}).get("document_ids", [])
    docs = db.scalars(select(ContentDocument).where(ContentDocument.id.in_(ids or [""]), ContentDocument.workspace_id == ws)).all()
    camp = db.get(Campaign, (g.summary or {}).get("campaign_id")) if (g.summary or {}).get("campaign_id") else None
    art = db.scalars(select(AgentMemory.key).where(AgentMemory.goal_id == g.id, AgentMemory.kind == "artifact")).all()
    return {**goal_out(g, counts), "task_list": [task_out(t, runs.get(t.id, []), full=True) for t in tasks],
            "messages": [{"id": m.id, "task_id": m.task_id, "sender": m.sender, "recipient": m.recipient, "kind": m.kind, "content": m.content, "created_at": m.created_at} for m in msgs],
            "documents": [{"id": d.id, "title": d.title, "kind": d.kind, "status": d.status} for d in docs], "campaign": {"id": camp.id, "name": camp.name, "status": camp.status} if camp else None,
            "artifacts": sorted(art)}


def _own_or(db, user, ws, g, perm="agents.control"):
    if g.created_by != user.id:
        require_perm(db, user, ws, perm)


@router.post("/goals/{gid}/cancel")
def cancel_goal(ws: str, gid: str, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "goal.submit")
    g = scoped(db, AgentGoal, gid, ws)
    _own_or(db, user, ws, g)
    try:
        orchestrator.cancel_goal(db, g, user)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return goal_out(g)


@router.post("/tasks/{tid}/retry")
def retry(ws: str, tid: str, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "agents.control")
    t = scoped(db, AgentTask, tid, ws)
    try:
        orchestrator.retry_task(db, t, user)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return task_out(t)


@router.post("/tasks/{tid}/cancel")
def cancel_task(ws: str, tid: str, db=Depends(get_db), user=Depends(current_user)):
    require_perm(db, user, ws, "agents.control")
    t = scoped(db, AgentTask, tid, ws)
    try:
        orchestrator.cancel_task(db, t, user)
    except ValueError as e:
        raise HTTPException(409, str(e))
    db.commit()
    return task_out(t)


@router.get("/overview")
def overview(ws: str, db=Depends(get_db), user=Depends(current_user)):
    """What the workforce is doing right now, from the database. Nothing here is estimated."""
    require_perm(db, user, ws, "read")
    w = db.get(Workspace, ws)
    off = w.agents_disabled or []
    tasks = db.scalars(select(AgentTask).where(AgentTask.workspace_id == ws).order_by(AgentTask.created_at.desc()).limit(2000)).all()
    last_err = {}
    last_run = {}
    for r, ag in db.execute(select(AgentRun, AgentTask.agent).join(AgentTask, AgentTask.id == AgentRun.task_id).where(AgentRun.workspace_id == ws).order_by(AgentRun.started_at.desc()).limit(500)).all():
        last_run.setdefault(ag, r.finished_at or r.started_at)
        if r.status == "FAILED" and ag not in last_err:
            last_err[ag] = {"error": r.error, "at": r.finished_at}
    out = []
    for name, a in AGENTS.items():
        mine = [t for t in tasks if t.agent == name]
        counts = {}
        for t in mine:
            counts[t.status] = counts.get(t.status, 0) + 1
        run = next((t for t in mine if t.status == "RUNNING"), None)
        out.append({"name": name, "label": a.label, "responsibility": a.responsibility, "tools": a.tools, "critical": a.critical, "enabled": name not in off, "counts": counts,
                    "retries": sum(max(t.attempts - 1, 0) for t in mine), "tokens": sum(t.input_tokens + t.output_tokens for t in mine),
                    "running": {"task_id": run.id, "title": run.title, "goal_id": run.goal_id, "started_at": run.started_at} if run else None,
                    "last_run_at": last_run.get(name), "last_error": last_err.get(name)})
    now = utcnow()
    beats = {b.name: b.beat_at for b in db.scalars(select(WorkerHeartbeat))}
    age = lambda n: round((now - beats[n]).total_seconds()) if n in beats else None
    q = {}
    for t in tasks:
        q[t.status] = q.get(t.status, 0) + 1
    gcount = dict(db.execute(select(AgentGoal.status, func.count()).where(AgentGoal.workspace_id == ws).group_by(AgentGoal.status)).all())
    return {"agents": out, "worker": {"agents_beat_age_seconds": age("agents"), "scheduler_beat_age_seconds": age("scheduler"), "alive": age("agents") is not None and age("agents") < 90},
            "queue": {"pending": q.get("PENDING", 0), "blocked": q.get("BLOCKED", 0), "running": q.get("RUNNING", 0), "failed": q.get("FAILED", 0)}, "goals": gcount, "paused": w.paused}


@router.get("/memory")
def memory(ws: str, kind: str | None = None, limit: int = 50, db=Depends(get_db), user=Depends(current_user)):
    """The shared context store: results published by the agents and insights kept from finished goals."""
    require_perm(db, user, ws, "read")
    q = select(AgentMemory).where(AgentMemory.workspace_id == ws, AgentMemory.kind.in_(["artifact", "insight"]))
    if kind in ("artifact", "insight"):
        q = q.where(AgentMemory.kind == kind)
    return [{"id": m.id, "goal_id": m.goal_id, "kind": m.kind, "key": m.key, "value": m.value, "created_at": m.created_at} for m in db.scalars(q.order_by(AgentMemory.created_at.desc()).limit(min(limit, 200)))]


def _toggle(ws, agent, enable, db, user):
    require_perm(db, user, ws, "automation.pause")
    if agent not in AGENTS:
        raise HTTPException(404, "Unknown agent")
    w = db.get(Workspace, ws)
    off = [a for a in (w.agents_disabled or []) if a != agent]
    w.agents_disabled = off if enable else sorted({*off, agent})
    record(db, ws, user.id, "agent.resumed" if enable else "agent.paused", "agent", agent)
    db.commit()
    return {"agent": agent, "enabled": enable}


@router.post("/{agent}/pause")
def pause_agent(ws: str, agent: str, db=Depends(get_db), user=Depends(current_user)):
    return _toggle(ws, agent, False, db, user)


@router.post("/{agent}/resume")
def resume_agent(ws: str, agent: str, db=Depends(get_db), user=Depends(current_user)):
    return _toggle(ws, agent, True, db, user)
