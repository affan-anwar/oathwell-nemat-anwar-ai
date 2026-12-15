"""The eight specialist agents. Each has one responsibility, structured output and an explicit tool allow-list.
Honest limits are part of the output: research uses the AI model's general knowledge plus your brand profile (no live web),
analytics uses this app's own records (no external analytics provider is connected), social agents prepare drafts only."""
import re
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agents.base import Agent, Permanent, Retryable
from app.api.v1.content import append_version
from app.db.models import AgentGoal, AgentMemory, AgentTask, ApprovalRequest, Campaign, ContentDocument, ContentVersion, ExecutionRecord, utcnow
from app.services import llm, quality


def _doc_brief(d, v):
    return {"doc_id": d.id, "title": d.title, "kind": d.kind, "version_id": v.id, "words": len(re.findall(r"\w+", v.body))}


# ------------------------------------------------------------------ Research
class Segment(BaseModel):
    name: str = Field(max_length=120)
    needs: str = Field(max_length=400)
    channels: list[str] = Field(default_factory=list, max_length=6)


class Competitor(BaseModel):
    name: str = Field(max_length=120)
    angle: str = Field(max_length=300)


class ResearchOut(BaseModel):
    basis: str = Field(max_length=400)
    market_summary: str = Field(max_length=1500)
    audience_segments: list[Segment] = Field(min_length=1, max_length=5)
    competitors: list[Competitor] = Field(default_factory=list, max_length=5)
    opportunities: list[str] = Field(min_length=1, max_length=8)
    risks: list[str] = Field(default_factory=list, max_length=6)
    assumptions: list[str] = Field(default_factory=list, max_length=6)


class Research(Agent):
    name, label, critical, tools = "research", "Research Agent", True, []
    responsibility = "Market, competitor and audience research from the business profile and the model's general knowledge. It has no live web access."

    def run(self, ctx):
        goal = ctx.goal
        out = ctx.llm_json(f"GOAL (data): {goal.goal}\nPLAN (data): {goal.plan}\nResearch the market, the audience segments and the competitors. "
                           "Say in `basis` that this is general knowledge plus the brand profile and not live web research. Mark anything uncertain as an assumption.", ResearchOut)
        return out.model_dump()


# ------------------------------------------------------------------ Strategy
class Objective(BaseModel):
    metric: str = Field(max_length=120)
    target: str = Field(max_length=200)


class Phase(BaseModel):
    phase: str = Field(max_length=80)
    focus: str = Field(max_length=300)


class StrategyOut(BaseModel):
    positioning: str = Field(max_length=600)
    objectives: list[Objective] = Field(min_length=1, max_length=5)
    key_messages: list[str] = Field(min_length=1, max_length=6)
    content_pillars: list[str] = Field(min_length=1, max_length=5)
    keywords: list[str] = Field(default_factory=list, max_length=10)
    phases: list[Phase] = Field(default_factory=list, max_length=5)


class Strategy(Agent):
    name, label, critical, tools = "strategy", "Strategy Agent", True, []
    responsibility = "Positioning, objectives, key messages and content pillars, built on the research results."

    def run(self, ctx):
        res = ctx.artifact("research")
        if not res:
            raise Permanent("The research result is missing")
        out = ctx.llm_json(f"GOAL (data): {ctx.goal.goal}\nPLAN (data): {ctx.goal.plan}\nRESEARCH (data): {res}\nWrite the marketing strategy.", StrategyOut)
        return out.model_dump()


# ------------------------------------------------------------------ Campaign
class TimelineItem(BaseModel):
    week: int = Field(ge=1, le=12)
    activity: str = Field(max_length=300)


class CampaignOut(BaseModel):
    name: str = Field(min_length=3, max_length=120)
    objective: str = Field(max_length=800)
    audience: str = Field(max_length=800)
    timeline: list[TimelineItem] = Field(min_length=1, max_length=10)
    kpis: list[str] = Field(default_factory=list, max_length=6)


class CampaignPlanner(Agent):
    name, label, critical, tools = "campaign", "Campaign Agent", True, ["create_campaign"]
    responsibility = "Turns the strategy into a campaign plan and creates the campaign record (as a draft) in the workspace."

    def run(self, ctx):
        st = ctx.artifact("strategy")
        if not st:
            raise Permanent("The strategy result is missing")
        done = ctx.recall(f"{ctx.task.id}:campaign")
        if done:  # a retry after a crash: the campaign already exists
            c = ctx.db.get(Campaign, done["campaign_id"])
            return {**done["plan"], "campaign_id": c.id, "reused": True}
        out = ctx.llm_json(f"GOAL (data): {ctx.goal.goal}\nPLAN (data): {ctx.goal.plan}\nSTRATEGY (data): {st}\nPlan the campaign timeline in weeks.", CampaignOut)
        ctx.tool("create_campaign")
        weeks = max(i.week for i in out.timeline)
        start = utcnow().date() + timedelta(days=7)
        channels = [c for c in (ctx.goal.plan.get("channels") or ["blog"])]
        c = Campaign(workspace_id=ctx.ws, name=out.name, objective=out.objective, audience=out.audience, channels=channels, start_date=start,
                     end_date=start + timedelta(days=7 * weeks), timezone="UTC", status="DRAFT", created_by=ctx.user.id)
        ctx.db.add(c)
        ctx.db.flush()
        plan = out.model_dump()
        ctx.remember(f"{ctx.task.id}:campaign", {"campaign_id": c.id, "plan": plan})
        return {**plan, "campaign_id": c.id, "reused": False}


# ------------------------------------------------------------------ Content
class Content(Agent):
    name, label, critical, tools = "content", "Content Agent", True, ["create_draft", "revise_draft"]
    responsibility = "Writes blog drafts for the campaign and, on request, revises a draft to fix specific issues. Drafts only: nothing is published."

    def run(self, ctx):
        if ctx.task.input.get("mode") == "revise":
            return self.revise(ctx)
        plan, st, camp = ctx.goal.plan, ctx.artifact("strategy"), ctx.artifact("campaign")
        if not (st and camp):
            raise Permanent("The strategy or campaign result is missing")
        ctx.tool("create_draft")
        n = int(plan.get("blog_posts", 1))
        lang = (ctx.profile.get("languages") or [None])[0]
        drafts = []
        for i in range(n):
            key = f"{ctx.task.id}:draft:{i}"
            done = ctx.recall(key)
            if done:
                d = ctx.db.get(ContentDocument, done["doc_id"])
                v = ctx.db.scalars(select(ContentVersion).where(ContentVersion.document_id == d.id).order_by(ContentVersion.number)).first()
                drafts.append({**_doc_brief(d, v), "reused": True})
                continue
            pillars = st.get("content_pillars") or ["the main offer"]
            brief = (f"Blog post {i + 1} of {n} for the campaign “{camp['name']}”. Objective: {camp['objective']}. Audience: {camp['audience']}. "
                     f"Content pillar: {pillars[i % len(pillars)]}. Key messages: {'; '.join(st.get('key_messages', []))}. "
                     f"Focus keywords: {', '.join(st.get('keywords', []))}. Tone: {plan.get('tone', 'professional')}. Write a complete, useful article with headings.")
            ctx.check()
            ctx._monthly_limit()
            try:
                out, used, usage = llm.generate(ctx.profile, "blog", brief, lang, ctx.cfg)
            except llm.LLMNotConfigured as e:
                raise Permanent(str(e))
            except llm.LLMError as e:
                ctx.usage(e.usage, "rejected" if e.usage else "failed")
                raise Retryable(str(e))
            ctx.usage(usage)
            d = ContentDocument(workspace_id=ctx.ws, campaign_id=camp["campaign_id"], kind="blog", title=out.title[:200], created_by=ctx.user.id)
            ctx.db.add(d)
            ctx.db.flush()
            meta = {"used_profile_fields": used, "meta_title": out.meta_title, "meta_description": out.meta_description, "model": usage.get("model"), "provider": usage.get("provider"),
                    "agent": "content", "goal_id": ctx.goal.id, "task_id": ctx.task.id}
            v = append_version(ctx.db, ctx.ws, ctx.user, d, out.body, meta, source="ai", extra={"agent": "content", "goal_id": ctx.goal.id})
            ctx.remember(key, {"doc_id": d.id})  # commits the draft too
            drafts.append({**_doc_brief(d, v), "reused": False})
        return {"drafts": drafts, "campaign_id": camp["campaign_id"]}

    def revise(self, ctx):
        ctx.tool("revise_draft")
        inp = ctx.task.input
        d = ctx.db.get(ContentDocument, inp["doc_id"])
        if not d or d.workspace_id != ctx.ws:
            raise Permanent("The document to revise was not found in this workspace")
        done = ctx.recall(f"{ctx.task.id}:revise:{d.id}")
        if done:
            return {**done, "reused": True}
        latest = ctx.db.scalars(select(ContentVersion).where(ContentVersion.document_id == d.id).order_by(ContentVersion.number.desc())).first()
        ctx.check()
        ctx._monthly_limit()
        fixes = "; ".join(inp.get("issues", []))[:240]
        try:
            out, used, usage = llm.transform(ctx.profile, "improve", d.title, latest.body, f"Fix these issues: {fixes}", ctx.cfg)
        except llm.LLMNotConfigured as e:
            raise Permanent(str(e))
        except llm.LLMError as e:
            ctx.usage(e.usage, "rejected" if e.usage else "failed")
            raise Retryable(str(e))
        ctx.usage(usage)
        meta = {**(latest.meta or {}), "agent": "content", "goal_id": ctx.goal.id, "task_id": ctx.task.id, "revision_of": latest.number, "fixed_issues": inp.get("issues", [])}
        v = append_version(ctx.db, ctx.ws, ctx.user, d, out.body, meta, source="ai", extra={"agent": "content", "goal_id": ctx.goal.id, "revision": True})
        res = {"doc_id": d.id, "new_version": v.number, "version_id": v.id, "fixed_issues": inp.get("issues", [])}
        ctx.remember(f"{ctx.task.id}:revise:{d.id}", res)
        return {**res, "reused": False}


# ------------------------------------------------------------------ SEO
def seo_audit(db, ws, doc, version, keywords, profile) -> dict:
    """Deterministic audit. Same input, same score. No AI involved."""
    issues, penalty = [], 0

    def add(code, level, msg, pts):
        nonlocal penalty
        issues.append({"code": code, "level": level, "message": msg})
        penalty += pts

    meta = version.meta or {}
    title = meta.get("meta_title") or doc.title
    words = re.findall(r"\w+", version.body)
    if not 30 <= len(title) <= 65:
        add("title_length", "warning", f"The title is {len(title)} characters. 30 to 65 works best in search results", 8)
    desc = meta.get("meta_description")
    if not desc:
        add("missing_meta_description", "warning", "There is no meta description", 8)
    elif not 70 <= len(desc) <= 160:
        add("meta_description_length", "warning", f"The meta description is {len(desc)} characters. 70 to 160 works best", 6)
    if doc.kind == "blog":
        if len(words) < 300:
            add("short_content", "warning", f"The article has {len(words)} words. 300 or more is recommended", 15)
        if not re.search(r"^#{1,3} |<h[1-3]", version.body, re.M):
            add("no_headings", "warning", "The article has no headings", 8)
    if keywords:
        head = (title + " " + " ".join(words[:150])).lower()
        if not any(k.lower() in head for k in keywords):
            add("keyword_missing", "warning", "None of the focus keywords appear in the title or the opening", 12)
        body_low = " ".join(words).lower()
        if words and sum(body_low.count(k.lower()) for k in keywords) / len(words) > 0.03:
            add("keyword_stuffing", "warning", "Focus keywords make up more than 3% of the text", 8)
    flags = quality.check(db, ws, doc, version, profile)
    for f in flags:
        penalty += 25 if f["level"] == "error" else 5
    return {"doc_id": doc.id, "title": doc.title, "version": version.number, "words": len(words), "score": max(0, 100 - penalty), "issues": issues, "quality_flags": flags}


class SeoOut(BaseModel):
    mode: str
    reports: list[dict]
    average_score: float | None
    before: dict | None = None
    delta: dict | None = None


class Seo(Agent):
    name, label, critical, tools = "seo", "SEO Agent", False, ["read_content"]
    responsibility = "Audits the drafts for search and quality: title, meta description, length, headings, keywords, forbidden phrases and claims. Deterministic, no AI."

    def run(self, ctx):
        ctx.tool("read_content")
        inp = ctx.task.input
        if inp.get("mode") == "recheck":
            ids, base = inp["doc_ids"], inp.get("baseline", {})
        else:
            c = ctx.artifact("content")
            if not c:
                raise Permanent("The content result is missing")
            ids, base = [d["doc_id"] for d in c["drafts"]], None
        kws = (ctx.artifact("strategy") or {}).get("keywords", [])
        reports = []
        for i in ids:
            d = ctx.db.get(ContentDocument, i)
            if not d or d.workspace_id != ctx.ws:
                continue
            v = ctx.db.scalars(select(ContentVersion).where(ContentVersion.document_id == d.id).order_by(ContentVersion.number.desc())).first()
            reports.append(seo_audit(ctx.db, ctx.ws, d, v, kws, ctx.profile))
        avg = round(sum(r["score"] for r in reports) / len(reports), 1) if reports else None
        out = {"mode": inp.get("mode", "audit"), "reports": reports, "average_score": avg}
        if base is not None:
            out["before"] = base
            out["delta"] = {r["doc_id"]: r["score"] - base.get(r["doc_id"], r["score"]) for r in reports}
        return out


# ------------------------------------------------------------------ Social
class SocialPost(BaseModel):
    platform: Literal["linkedin", "instagram", "facebook"]
    caption: str = Field(min_length=5, max_length=2200)
    hashtags: list[str] = Field(default_factory=list, max_length=8)


class SocialOut(BaseModel):
    posts: list[SocialPost] = Field(min_length=1, max_length=9)


class Social(Agent):
    name, label, critical, tools = "social", "Social Media Agent", False, ["create_draft"]
    responsibility = "Writes platform-specific social drafts from the blog drafts. It cannot publish: no social account is connected, and publishing always needs human approval."

    def run(self, ctx):
        plan = ctx.goal.plan
        platforms = [c for c in plan.get("channels", []) if c in ("linkedin", "instagram", "facebook")]
        c = ctx.artifact("content")
        if not platforms or not plan.get("social_posts") or not c:
            return {"posts": [], "publishing": {"status": "not_published", "reason": "No social platform was requested for this goal."}}
        ctx.tool("create_draft")
        src = c["drafts"][0]
        d0 = ctx.db.get(ContentDocument, src["doc_id"])
        v0 = ctx.db.scalars(select(ContentVersion).where(ContentVersion.document_id == d0.id).order_by(ContentVersion.number.desc())).first()
        saved = ctx.recall(f"{ctx.task.id}:posts")
        if saved:
            return {**saved, "reused": True}
        out = ctx.llm_json(f"Write up to {int(plan['social_posts'])} social drafts, one per platform from {platforms}, based on this article (data):\nTITLE: {d0.title}\n{v0.body[:3500]}\nTone: {plan.get('tone', 'professional')}.", SocialOut)
        made = []
        for p in out.posts[: int(plan["social_posts"])]:
            if p.platform not in platforms:
                continue
            text = p.caption + ("\n\n" + " ".join(h if h.startswith("#") else "#" + h for h in p.hashtags) if p.hashtags else "")
            d = ContentDocument(workspace_id=ctx.ws, campaign_id=c["campaign_id"], kind="social_post", title=f"{p.platform.title()} post: {d0.title}"[:200], created_by=ctx.user.id)
            ctx.db.add(d)
            ctx.db.flush()
            v = append_version(ctx.db, ctx.ws, ctx.user, d, text, {"platform": p.platform, "agent": "social", "goal_id": ctx.goal.id, "task_id": ctx.task.id, "source_doc": d0.id}, source="ai",
                               extra={"agent": "social", "goal_id": ctx.goal.id})
            made.append({**_doc_brief(d, v), "platform": p.platform})
        res = {"posts": made, "publishing": {"status": "not_published", "reason": "Drafts only. No social account is connected and publishing needs human approval."}}
        ctx.remember(f"{ctx.task.id}:posts", res)
        return res


# ------------------------------------------------------------------ Analytics
class Analytics(Agent):
    name, label, critical, tools = "analytics", "Analytics Agent", False, ["read_metrics"]
    responsibility = "Measures this goal and the workspace's publishing history from the app's own records. External analytics (reach, clicks, conversions) is BLOCKED until a provider is connected."

    def run(self, ctx):
        ctx.tool("read_metrics")
        db, ws, goal = ctx.db, ctx.ws, ctx.goal
        tasks = db.scalars(select(AgentTask).where(AgentTask.goal_id == goal.id)).all()
        seo = ctx.artifact("seo") or {}
        content = ctx.artifact("content") or {}
        social = ctx.artifact("social") or {}
        by = {}
        for t in tasks:
            by[t.status] = by.get(t.status, 0) + 1
        since = utcnow() - timedelta(days=30)
        appr = dict(db.execute(select(ApprovalRequest.status, func.count()).where(ApprovalRequest.workspace_id == ws, ApprovalRequest.created_at >= since).group_by(ApprovalRequest.status)).all())
        execs = dict(db.execute(select(ExecutionRecord.status, func.count()).where(ExecutionRecord.workspace_id == ws, ExecutionRecord.created_at >= since).group_by(ExecutionRecord.status)).all())
        docs = dict(db.execute(select(ContentDocument.status, func.count()).where(ContentDocument.workspace_id == ws).group_by(ContentDocument.status)).all())
        published, failed = execs.get("PUBLISHED", 0), execs.get("FAILED", 0)
        rate = round(published / (published + failed), 3) if (published + failed) else None
        gm = {"blog_drafts": len(content.get("drafts", [])), "social_drafts": len(social.get("posts", [])), "seo_average": seo.get("average_score"),
              "tasks": by, "retried_tasks": sum(1 for t in tasks if t.attempts > 1), "tokens_used": goal.tokens_used, "token_budget": goal.token_budget}
        obs = []
        if gm["seo_average"] is not None:
            obs.append(f"The drafts score {gm['seo_average']} out of 100 on the SEO audit.")
        if gm["retried_tasks"]:
            obs.append(f"{gm['retried_tasks']} task(s) needed a retry.")
        obs.append("Nothing from this goal is published yet. Drafts wait for human approval." if not published else f"{published} post(s) were published in the last 30 days.")
        return {"goal_metrics": gm, "workspace_metrics": {"window_days": 30, "approvals": appr, "executions": execs, "publish_success_rate": rate, "content_by_status": docs},
                "external": {"status": "BLOCKED", "reason": "No analytics provider is connected, so reach, clicks and conversions are unavailable."}, "observations": obs}


# ------------------------------------------------------------------ Optimization
class Optimization(Agent):
    name, label, critical, tools = "optimization", "Optimization Agent", False, ["read_metrics", "read_memory"]
    responsibility = "Compares results with objectives and with earlier goals' stored insights, then proposes improvements. The Super Agent turns approved-safe recommendations into follow-up tasks."

    def run(self, ctx):
        ctx.tool("read_metrics")
        ctx.tool("read_memory")
        seo, ana = ctx.artifact("seo") or {}, ctx.artifact("analytics") or {}
        recs = []
        for r in seo.get("reports", []):
            if r["score"] < 80:
                issues = [i["message"] for i in r["issues"]] + [f["message"] for f in r["quality_flags"] if f["level"] == "error"]
                recs.append({"id": f"revise:{r['doc_id']}", "priority": "high" if r["score"] < 60 else "medium", "text": f"Revise “{r['title']}” (SEO score {r['score']}) to fix: " + "; ".join(issues[:4]),
                             "evidence": [f"seo report for document {r['doc_id']}: score {r['score']}"], "follow_up": {"action": "revise", "doc_id": r["doc_id"], "issues": issues[:4], "baseline_score": r["score"]}})
        if ana.get("goal_metrics", {}).get("retried_tasks"):
            recs.append({"id": "provider-reliability", "priority": "low", "text": "Some tasks needed retries. Check the AI provider's status and your rate limits.", "evidence": [f"{ana['goal_metrics']['retried_tasks']} retried task(s)"], "follow_up": None})
        if not ana.get("workspace_metrics", {}).get("executions", {}).get("PUBLISHED"):
            recs.append({"id": "approve-drafts", "priority": "medium", "text": "Review and approve the drafts. Analytics become available only after posts are published and a provider is connected.", "evidence": ["no published posts in the last 30 days"], "follow_up": None})
        prior = ctx.db.scalars(select(AgentMemory).where(AgentMemory.workspace_id == ctx.ws, AgentMemory.kind == "insight", AgentMemory.key == "goal_summary", AgentMemory.goal_id != ctx.goal.id)
                               .order_by(AgentMemory.created_at.desc()).limit(5)).all()
        hist = None
        scores = [m.value.get("seo_average") for m in prior if m.value.get("seo_average") is not None]
        if scores and seo.get("average_score") is not None:
            avg = round(sum(scores) / len(scores), 1)
            hist = {"earlier_goals": len(scores), "earlier_average": avg, "this_goal": seo["average_score"], "change": round(seo["average_score"] - avg, 1), "evidence_memory_ids": [m.id for m in prior]}
            recs.append({"id": "history", "priority": "low", "text": f"SEO quality is {'above' if hist['change'] >= 0 else 'below'} the average of your last {len(scores)} goal(s) ({avg}) by {abs(hist['change'])} points.",
                         "evidence": [f"memory {m.id}" for m in prior[:3]], "follow_up": None})
        return {"recommendations": recs, "historical_comparison": hist}
