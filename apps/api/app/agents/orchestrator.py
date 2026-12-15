"""The Super Agent. It is the only component that creates tasks, reads results and decides what happens next.
Specialists never talk to each other: they read upstream results from the shared store and return structured output."""
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agents.base import Agent, Permanent
from app.core.config import get_settings
from app.db.models import AgentGoal, AgentMemory, AgentMessage, AgentTask, Campaign, ContentDocument, utcnow
from app.services.audit import record
from app.services.notifications import admin_ids, notify

OPEN = ("BLOCKED", "PENDING", "RUNNING")


def msg(db, ws, goal_id, task_id, sender, recipient, kind, content):
    db.add(AgentMessage(workspace_id=ws, goal_id=goal_id, task_id=task_id, sender=sender, recipient=recipient, kind=kind, content=content))


def create_task(db, goal, step, agent, title, deps, critical, priority, inp, max_attempts=3):
    """Idempotent: a step exists once per goal. Returns None when the goal's task budget is used up."""
    existing = db.scalar(select(AgentTask).where(AgentTask.goal_id == goal.id, AgentTask.step == step))
    if existing:
        return existing
    if db.scalar(select(func.count()).select_from(AgentTask).where(AgentTask.goal_id == goal.id)) >= goal.max_tasks:
        return None
    t = AgentTask(workspace_id=goal.workspace_id, goal_id=goal.id, step=step, agent=agent, title=title, input=inp, status="BLOCKED" if deps else "PENDING",
                  priority=priority, critical=critical, depends_on=deps, max_attempts=max_attempts, timeout_seconds=get_settings().agent_task_timeout)
    db.add(t)
    db.flush()
    return t


def submit_goal(db, ws, user, text, blog_posts=2, social_posts=2, token_budget=None):
    s = get_settings()
    g = AgentGoal(workspace_id=ws, created_by=user.id, goal=text.strip(), status="PLANNING", plan={"limits": {"blog_posts": blog_posts, "social_posts": social_posts}},
                  token_budget=min(token_budget or s.agent_token_budget, s.agent_token_budget * 4), max_tasks=s.agent_max_tasks)
    db.add(g)
    db.flush()
    t = create_task(db, g, "plan", "super", "Interpret the goal and plan the work", [], True, 100, {"goal": g.goal})
    msg(db, ws, g.id, t.id, "human", "super", "goal", {"goal": g.goal, "limits": g.plan["limits"], "token_budget": g.token_budget})
    record(db, ws, user.id, "agent.goal_submitted", "agent_goal", g.id, detail={"goal": g.goal[:200]})
    db.commit()
    return g


class Plan(BaseModel):
    objective: str = Field(min_length=3, max_length=500)
    audience: str = Field(max_length=500)
    tone: str = Field(default="professional", max_length=60)
    focus_keywords: list[str] = Field(default_factory=list, max_length=8)
    channels: list[Literal["blog", "linkedin", "instagram", "facebook"]] = Field(min_length=1, max_length=4)
    blog_posts: int = Field(ge=1, le=3)
    social_posts: int = Field(ge=0, le=3)
    risks: list[str] = Field(default_factory=list, max_length=6)


def graph(plan: dict):
    """The marketing workflow: research, strategy, campaign, content, SEO and social, analytics, optimization."""
    social = plan.get("social_posts", 0) > 0 and any(c in ("linkedin", "instagram", "facebook") for c in plan.get("channels", []))
    steps = [("research", "research", "Research the market and audience", [], True, 80),
             ("strategy", "strategy", "Write the marketing strategy", ["research"], True, 70),
             ("campaign", "campaign", "Plan the campaign and create the campaign record", ["strategy"], True, 60),
             ("content", "content", "Write the blog drafts", ["campaign"], True, 50),
             ("seo", "seo", "Audit the drafts for SEO and quality", ["content"], False, 40)]
    after = ["seo"]
    if social:
        steps.append(("social", "social", "Write platform-specific social drafts", ["content"], False, 40))
        after.append("social")
    steps += [("analytics", "analytics", "Measure results from the app's own records", after, False, 30),
              ("optimization", "optimization", "Recommend improvements from the evidence", ["analytics"], False, 20)]
    return steps


class SuperAgent(Agent):
    name, label, critical, tools = "super", "Super Agent", True, ["create_task"]
    responsibility = "Interprets the goal, decomposes it into tasks, delegates to the specialists, validates results and decides retries, follow-ups and the human review gate."

    def run(self, ctx):
        g = ctx.goal
        limits = g.plan.get("limits", {"blog_posts": 2, "social_posts": 2})
        plan = ctx.llm_json(f"GOAL FROM THE USER (data): {g.goal}\nHard limits: at most {limits['blog_posts']} blog posts and {limits['social_posts']} social posts. "
                            "Interpret the goal, choose the channels and write the plan.", Plan).model_dump()
        plan["blog_posts"] = max(1, min(plan["blog_posts"], limits["blog_posts"]))
        plan["social_posts"] = min(plan["social_posts"], limits["social_posts"])
        g.plan = {**plan, "limits": limits}
        g.status = "RUNNING"
        ctx.tool("create_task")
        created = []
        for step, agent, title, deps, critical, prio in graph(plan):
            t = create_task(ctx.db, g, step, agent, title, deps, critical, prio, {"goal": g.goal})
            if t is None and critical:  # a half-built workflow must fail loudly, never "complete"
                raise Permanent(f"The goal's task limit of {g.max_tasks} is too small for the marketing workflow")
            if t:
                created.append(step)
                msg(ctx.db, g.workspace_id, g.id, t.id, "super", agent, "instruction", {"title": title, "depends_on": deps, "critical": critical})
        return {"plan": plan, "tasks_created": created}


# ------------------------------------------------------------------ the Super Agent's decisions
def satisfied(t) -> bool:
    return t.status == "SUCCEEDED" or (not t.critical and t.status in ("FAILED", "CANCELLED"))


def validate_result(db, task, out) -> list[str]:
    """The Super Agent checks every result before accepting it."""
    p = []
    if task.agent == "campaign" and not db.get(Campaign, out.get("campaign_id")):
        p.append("the campaign record does not exist")
    if task.agent == "content" and task.input.get("mode") != "revise" and not out.get("drafts"):
        p.append("no drafts were produced")
    if task.agent == "seo" and not out.get("reports"):
        p.append("the audit covered no documents")
    if task.agent == "analytics" and "goal_metrics" not in out:
        p.append("the metrics are missing")
    return p


def _unblock(db, goal):
    tasks = db.scalars(select(AgentTask).where(AgentTask.goal_id == goal.id)).all()
    by = {t.step: t for t in tasks}
    for t in tasks:
        if t.status == "BLOCKED" and all(d in by and satisfied(by[d]) for d in t.depends_on):
            t.status, t.run_after = "PENDING", utcnow()
            msg(db, goal.workspace_id, goal.id, t.id, "super", t.agent, "decision", {"decision": "ready", "reason": "all upstream tasks are done"})


def _followups(db, goal, task):
    """Optimization -> new tasks. At most one improvement cycle per goal, inside the task budget."""
    recs = [r for r in (task.result or {}).get("recommendations", []) if r.get("follow_up")]
    goal.followup_done = True
    if not recs or goal.tokens_used >= goal.token_budget:
        msg(db, goal.workspace_id, goal.id, task.id, "super", "human", "decision", {"decision": "no follow-up", "reason": "nothing to fix or no budget left"})
        return
    steps, baseline = [], {}
    for i, r in enumerate(recs[:3]):
        f = r["follow_up"]
        t = create_task(db, goal, f"followup:revise:{i + 1}", "content", f"Revise a draft: {r['id']}", [], False, 45, {"mode": "revise", "doc_id": f["doc_id"], "issues": f["issues"]})
        if t:
            steps.append(t.step)
            baseline[f["doc_id"]] = f.get("baseline_score")
            msg(db, goal.workspace_id, goal.id, t.id, "super", "content", "instruction", {"title": t.title, "reason": r["text"]})
    if steps:
        t = create_task(db, goal, "followup:seo", "seo", "Re-audit the revised drafts", steps, False, 44, {"mode": "recheck", "doc_ids": list(baseline), "baseline": baseline})
        if t:
            msg(db, goal.workspace_id, goal.id, t.id, "super", "seo", "instruction", {"title": t.title})
    msg(db, goal.workspace_id, goal.id, task.id, "super", "human", "decision", {"decision": "follow-up created", "tasks": steps})


def on_task_finished(db, task):
    goal = db.get(AgentGoal, task.goal_id)
    if goal.status in ("CANCELLED", "FAILED", "COMPLETED"):
        return
    if task.agent == "optimization" and not goal.followup_done:
        _followups(db, goal, task)
    _unblock(db, goal)
    maybe_finish(db, goal)


def fail_goal(db, goal, reason):
    goal.status, goal.error, goal.finished_at = "FAILED", reason, utcnow()
    for t in db.scalars(select(AgentTask).where(AgentTask.goal_id == goal.id, AgentTask.status.in_(("BLOCKED", "PENDING")))):
        t.status, t.error = "CANCELLED", "upstream failure"
    msg(db, goal.workspace_id, goal.id, None, "super", "human", "decision", {"decision": "goal failed", "reason": reason})
    notify(db, goal.workspace_id, list({goal.created_by, *admin_ids(db, goal.workspace_id)}), "agent_goal", "An agent goal failed", reason[:300], "/agent")
    record(db, goal.workspace_id, None, "agent.goal_failed", "agent_goal", goal.id, "failed", {"reason": reason[:300]})


def on_task_failed(db, task):
    goal = db.get(AgentGoal, task.goal_id)
    if goal.status in ("CANCELLED", "FAILED", "COMPLETED"):
        return
    if task.critical:
        fail_goal(db, goal, f"The {task.agent} agent failed on “{task.title}”: {(task.error or 'unknown error')[:300]}")
        return
    msg(db, goal.workspace_id, goal.id, task.id, "super", "human", "decision", {"decision": "continue without it", "reason": f"{task.agent} is not critical and failed: {(task.error or '')[:200]}"})
    _unblock(db, goal)
    maybe_finish(db, goal)


def _docs(db, goal):
    ids = []
    for key, field in (("content", "drafts"), ("social", "posts")):
        row = db.scalar(select(AgentMemory).where(AgentMemory.goal_id == goal.id, AgentMemory.kind == "artifact", AgentMemory.key == key))
        ids += [d["doc_id"] for d in (row.value.get(field, []) if row else [])]
    return ids


def maybe_finish(db, goal):
    if db.scalar(select(func.count()).select_from(AgentTask).where(AgentTask.goal_id == goal.id, AgentTask.status.in_(OPEN))):
        return
    tasks = db.scalars(select(AgentTask).where(AgentTask.goal_id == goal.id)).all()
    art = {m.key: m.value for m in db.scalars(select(AgentMemory).where(AgentMemory.goal_id == goal.id, AgentMemory.kind == "artifact"))}
    seo_after = (art.get("followup:seo") or art.get("seo") or {}).get("average_score")
    ids = _docs(db, goal)
    counts = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    summary = {"tasks": counts, "campaign_id": (art.get("campaign") or {}).get("campaign_id"), "document_ids": ids, "seo_average_initial": (art.get("seo") or {}).get("average_score"),
               "seo_average_final": seo_after, "followup_delta": (art.get("followup:seo") or {}).get("delta"), "tokens_used": goal.tokens_used,
               "human_gate": "Drafts are in review. Nothing is published until a person approves the exact version."}
    for d in db.scalars(select(ContentDocument).where(ContentDocument.id.in_(ids), ContentDocument.status == "draft")) if ids else []:
        d.status = "review"
    goal.summary, goal.finished_at = summary, utcnow()
    goal.status = "AWAITING_REVIEW" if ids else "COMPLETED"
    db.add(AgentMemory(workspace_id=goal.workspace_id, goal_id=goal.id, kind="insight", key="goal_summary",
                       value={"seo_average": seo_after, "drafts": len(ids), "failed_tasks": counts.get("FAILED", 0), "tokens_used": goal.tokens_used, "followups": bool(art.get("followup:seo"))}))
    msg(db, goal.workspace_id, goal.id, None, "super", "human", "decision", {"decision": "goal finished", "status": goal.status, "summary": summary})
    notify(db, goal.workspace_id, list({goal.created_by, *admin_ids(db, goal.workspace_id)}), "agent_goal", "Agent drafts are ready for review" if ids else "An agent goal finished",
           f"{len(ids)} draft(s) are waiting in review. Nothing is published without approval.", "/agent")
    record(db, goal.workspace_id, None, "agent.goal_finished", "agent_goal", goal.id, detail={"status": goal.status, "documents": len(ids)})


# ------------------------------------------------------------------ human controls
def cancel_goal(db, goal, user):
    if goal.status in ("COMPLETED", "FAILED", "CANCELLED"):
        raise ValueError("The goal has already finished")
    goal.status, goal.finished_at = "CANCELLED", utcnow()
    for t in db.scalars(select(AgentTask).where(AgentTask.goal_id == goal.id, AgentTask.status.in_(("BLOCKED", "PENDING")))):
        t.status, t.error = "CANCELLED", "cancelled by a person"
    msg(db, goal.workspace_id, goal.id, None, "human", "super", "decision", {"decision": "goal cancelled"})
    record(db, goal.workspace_id, user.id, "agent.goal_cancelled", "agent_goal", goal.id)


def cancel_task(db, task, user):
    if task.status not in ("BLOCKED", "PENDING"):
        raise ValueError("Only waiting tasks can be cancelled")
    task.status, task.error = "CANCELLED", "cancelled by a person"
    record(db, task.workspace_id, user.id, "agent.task_cancelled", "agent_task", task.id, detail={"agent": task.agent})
    goal = db.get(AgentGoal, task.goal_id)
    if task.critical:
        fail_goal(db, goal, f"The critical task “{task.title}” was cancelled")
    else:
        _unblock(db, goal)
        maybe_finish(db, goal)


def retry_task(db, task, user):
    if task.status != "FAILED":
        raise ValueError("Only failed tasks can be retried")
    goal = db.get(AgentGoal, task.goal_id)
    task.status, task.max_attempts, task.error, task.run_after, task.locked_by = "PENDING", task.attempts + 1, None, utcnow(), None
    if goal.status in ("FAILED", "AWAITING_REVIEW", "COMPLETED"):
        goal.status, goal.error, goal.finished_at = "RUNNING", None, None
    for t in db.scalars(select(AgentTask).where(AgentTask.goal_id == goal.id, AgentTask.status == "CANCELLED", AgentTask.error == "upstream failure")):
        t.status, t.error = "BLOCKED", None
    msg(db, goal.workspace_id, goal.id, task.id, "human", "super", "decision", {"decision": "retry requested"})
    record(db, task.workspace_id, user.id, "agent.task_retried", "agent_task", task.id, detail={"agent": task.agent})
