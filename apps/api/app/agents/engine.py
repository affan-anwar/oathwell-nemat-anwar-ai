"""The worker engine. The agent_tasks table is the persistent queue, so a restart loses nothing.
Several workers are safe: a task is claimed with one conditional UPDATE, so only one worker gets it."""
import logging
from datetime import timedelta

from sqlalchemy import select, update

from app.agents import orchestrator
from app.agents.base import AgentError, Ctx, PermissionLost, Retryable
from app.agents.registry import AGENTS
from app.core.config import get_settings
from app.db.models import AgentGoal, AgentMemory, AgentRun, AgentTask, WorkerHeartbeat, Workspace, utcnow

log = logging.getLogger("agents")
GOAL_TIMEOUT = timedelta(minutes=60)


def backoff(attempt: int) -> int:
    """Exponential: base, 2x, 4x ... capped at 10 minutes."""
    return min(get_settings().agent_backoff_base * 2 ** (attempt - 1), 600)


def beat(db, now) -> None:
    hb = db.get(WorkerHeartbeat, "agents")
    if hb:
        hb.beat_at = now
    else:
        db.add(WorkerHeartbeat(name="agents", beat_at=now))
    db.commit()


def claim_next(db, worker: str, now):
    rows = db.execute(select(AgentTask, Workspace.paused, Workspace.agents_disabled).join(Workspace, Workspace.id == AgentTask.workspace_id)
                      .join(AgentGoal, AgentGoal.id == AgentTask.goal_id)
                      .where(AgentTask.status == "PENDING", AgentTask.run_after <= now, AgentGoal.status.in_(("PLANNING", "RUNNING")))
                      .order_by(AgentTask.priority.desc(), AgentTask.created_at).limit(25)).all()
    for t, paused, off in rows:
        if paused or t.agent in (off or []):
            continue  # a paused workspace or a paused agent is never claimed
        res = db.execute(update(AgentTask).where(AgentTask.id == t.id, AgentTask.status == "PENDING")
                         .values(status="RUNNING", locked_by=worker, lease_until=now + timedelta(seconds=t.timeout_seconds + 60), attempts=AgentTask.attempts + 1, started_at=utcnow()))
        db.commit()
        if res.rowcount == 1:
            db.refresh(t)
            return t
    return None


def _summary(out: dict) -> dict:
    return {k: (f"{len(v)} item(s)" if isinstance(v, (list, dict)) else v) for k, v in list(out.items())[:8]}


def _artifact(db, task, out):
    row = db.scalar(select(AgentMemory).where(AgentMemory.goal_id == task.goal_id, AgentMemory.kind == "artifact", AgentMemory.key == task.step))
    if row:
        row.value, row.task_id = out, task.id
    else:
        db.add(AgentMemory(workspace_id=task.workspace_id, goal_id=task.goal_id, kind="artifact", key=task.step, value=out, task_id=task.id))


def _lost(db, run_id, why):
    db.rollback()
    run = db.get(AgentRun, run_id)
    if run:
        run.status, run.error, run.finished_at = "FAILED", why, utcnow()
        db.commit()
    return "LOST"


def run_task(db, task_id: str, worker: str, now=None) -> str:
    """Runs one claimed task. Outcomes: SUCCEEDED, RETRY, FAILED, CANCELLED, LOST (another worker owns it)."""
    now = now or utcnow()
    task = db.get(AgentTask, task_id)
    if task is None or task.status != "RUNNING" or task.locked_by != worker:
        return "LOST"  # never execute a task this worker does not own
    goal = db.get(AgentGoal, task.goal_id)
    agent = AGENTS[task.agent]
    run = AgentRun(task_id=task.id, workspace_id=task.workspace_id, attempt=task.attempts, worker_id=worker)
    db.add(run)
    db.commit()
    run_id, tin0, tout0 = run.id, task.input_tokens, task.output_tokens
    try:
        ctx = Ctx(db, agent, task, goal, deadline=utcnow() + timedelta(seconds=task.timeout_seconds))
        ctx.authorize()  # governance is re-checked immediately before every task
        ctx.check()
        out = agent.run(ctx)
        problems = orchestrator.validate_result(db, task, out)
        if problems:
            raise Retryable("The result failed validation: " + "; ".join(problems))
        db.refresh(goal)
        cancelled = goal.status == "CANCELLED"
        # Atomic completion: only the worker that still owns the task may finish it.
        res = db.execute(update(AgentTask).where(AgentTask.id == task_id, AgentTask.status == "RUNNING", AgentTask.locked_by == worker)
                         .values(status="CANCELLED" if cancelled else "SUCCEEDED", result=None if cancelled else out, error="goal was cancelled while this task ran" if cancelled else None,
                                 finished_at=utcnow(), locked_by=None, lease_until=None))
        if res.rowcount != 1:
            return _lost(db, run_id, "the task was taken over by another worker")
        task = db.get(AgentTask, task_id)
        db.refresh(task)
        run = db.get(AgentRun, run_id)
        run.finished_at, run.input_tokens, run.output_tokens = utcnow(), task.input_tokens - tin0, task.output_tokens - tout0
        if cancelled:
            run.status = "FAILED"
            run.error = "goal was cancelled"
            db.commit()
            return "CANCELLED"
        run.status = "SUCCEEDED"
        _artifact(db, task, out)  # published to the shared context store
        orchestrator.msg(db, task.workspace_id, task.goal_id, task.id, task.agent, "super", "result", {"attempt": task.attempts, "summary": _summary(out)})
        db.commit()
        orchestrator.on_task_finished(db, task)
        db.commit()
        return "SUCCEEDED"
    except Exception as e:  # noqa: BLE001  every failure is recorded, never swallowed
        db.rollback()  # drop partial work; what was already committed (usage, "work" memory) lets a retry resume without duplicates
        task, run = db.get(AgentTask, task_id), db.get(AgentRun, run_id)
        if task.status != "RUNNING" or task.locked_by != worker:
            return _lost(db, run_id, "the task was taken over by another worker")
        goal = db.get(AgentGoal, task.goal_id)
        err = str(e) if isinstance(e, AgentError) else f"{type(e).__name__}: {e}"
        retryable = isinstance(e, Retryable) or not isinstance(e, AgentError)
        run.status, run.error, run.finished_at = "FAILED", err[:1000], utcnow()
        run.input_tokens, run.output_tokens = task.input_tokens - tin0, task.output_tokens - tout0
        task.error, task.locked_by, task.lease_until = err[:1000], None, None
        orchestrator.msg(db, task.workspace_id, task.goal_id, task.id, task.agent, "super", "error", {"attempt": task.attempts, "error": err[:500], "retryable": retryable})
        if goal.status == "CANCELLED":
            task.status, task.finished_at = "CANCELLED", utcnow()
            db.commit()
            return "CANCELLED"
        if retryable and task.attempts < task.max_attempts:
            delay = backoff(task.attempts)
            task.status, task.run_after = "PENDING", now + timedelta(seconds=delay)
            orchestrator.msg(db, task.workspace_id, task.goal_id, task.id, "super", task.agent, "decision", {"decision": "retry", "in_seconds": delay, "attempt": task.attempts, "of": task.max_attempts})
            db.commit()
            return "RETRY"
        task.status, task.finished_at = "FAILED", utcnow()
        db.commit()
        orchestrator.on_task_failed(db, task)
        db.commit()
        log.warning("task %s (%s) failed: %s", task.id, task.agent, err)
        return "FAILED"


def recover_stale(db, now) -> int:
    """Tasks whose worker vanished (lease expired) are retried or failed. Goals that run too long are failed."""
    n = 0
    for t in db.scalars(select(AgentTask).where(AgentTask.status == "RUNNING", AgentTask.lease_until < now)).all():
        r = db.scalars(select(AgentRun).where(AgentRun.task_id == t.id, AgentRun.status == "RUNNING").order_by(AgentRun.started_at.desc())).first()
        if r:
            r.status, r.error, r.finished_at = "FAILED", "worker lost: the lease expired", utcnow()
        t.error, t.locked_by, t.lease_until = "worker lost: the lease expired", None, None
        orchestrator.msg(db, t.workspace_id, t.goal_id, t.id, "super", t.agent, "decision", {"decision": "recovered a task whose worker was lost", "attempt": t.attempts})
        if t.attempts < t.max_attempts:
            t.status, t.run_after = "PENDING", now
            db.commit()
        else:
            t.status, t.finished_at = "FAILED", utcnow()
            db.commit()
            orchestrator.on_task_failed(db, t)
            db.commit()
        n += 1
    for g in db.scalars(select(AgentGoal).where(AgentGoal.status.in_(("PLANNING", "RUNNING")), AgentGoal.created_at < now - GOAL_TIMEOUT)).all():
        orchestrator.fail_goal(db, g, "The goal did not finish within 60 minutes")
        db.commit()
        n += 1
    return n


def process_pending(db, worker: str = "worker", now=None, max_tasks: int = 10) -> list[tuple[str, str]]:
    """One pass of the worker: heartbeat, recovery, then run up to `max_tasks` ready tasks. Returns [(task_id, outcome)]."""
    fixed = now is not None  # tests pass a fixed clock; the real worker reads the clock again for every claim
    now = now or utcnow()
    beat(db, now)
    recover_stale(db, now)
    done = []
    for _ in range(max_tasks):
        at = now if fixed else utcnow()  # a task unblocked a moment ago is due now, so a chain of tasks runs in one pass
        t = claim_next(db, worker, at)
        if not t:
            break
        done.append((t.id, run_task(db, t.id, worker, at)))
    return done
