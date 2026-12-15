from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import current_user, require_perm
from app.core.config import get_settings
from app.db.models import AiUsage, utcnow
from app.db.session import get_db
from app.services import llm
from app.services.ai_config import enforce_rate, resolve_cfg, who

router = APIRouter(prefix="/workspaces/{ws}/assistant", tags=["assistant"])

GUIDE = """You are the help assistant inside NematAnwar AI, an approval-first AI marketing platform. You answer questions about how to USE the app. Be short, friendly and clear, in simple English. Use only the facts below. If something is not covered, say you are not sure and suggest asking the workspace Owner. Never invent features. You cannot take actions, you cannot see anyone's campaigns or private data, and you cannot publish anything.

Facts about the app:
- Pages in the sidebar: Dashboard, Campaigns, Content Studio, Agent Control Center, Calendar, Approvals, Publishing, Analytics, Integrations, Team, Audit Log, Brand Voice, Settings. The Owner also sees Owner Console.
- Workflow: write or generate a draft in Content Studio, request approval for that exact version, an Admin or the Owner approves it, then it publishes to WordPress now or at the scheduled time. Editing after approval cancels the approval. Nothing is published without approval.
- AI setup: the Owner opens Owner Console > AI Providers, pastes an API key (Claude or OpenAI) and presses Connect. Until then, Generate draft shows a setup message.
- WordPress: Integrations > Connect WordPress (site address, username, application password).
- Not built yet: Instagram, LinkedIn and Facebook posting, real analytics numbers, automatic festival campaigns, face gestures.
- Brand Voice: saved brand details are sent to the AI with every request.
- Roles: Owner (full control), Admin, Super Agent, Editor, Viewer, and limited agent roles. Only the Owner can change theme colours, AI keys and use emergency shutdown.
- Dark or Light mode: the button in the top bar. The Owner sets brand colours in Owner Console > Theme Studio.
- Calendar shows scheduled posts and Hijri dates. The Publishing page shows failed or unclear posts and lets you retry or check the site.
- Gestures: an optional camera swipe in Settings. Alt + Left or Right Arrow also changes pages.
- Emergency pause is in the top bar for people who are allowed to pause."""


class Msg(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)


class ChatIn(BaseModel):
    messages: list[Msg] = Field(min_length=1, max_length=20)


@router.post("/chat")
def chat(ws: str, body: ChatIn, db=Depends(get_db), user=Depends(current_user)):
    """Help chat for every member. It sees only the conversation and the app guide above. No workspace data, no tools, no actions."""
    require_perm(db, user, ws, "read")
    if body.messages[-1].role != "user":
        raise HTTPException(422, "The last message must be from you")
    s = get_settings()
    month = utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    used = db.scalar(select(func.count()).select_from(AiUsage).where(AiUsage.workspace_id == ws, AiUsage.created_at >= month))
    if used >= s.ai_monthly_limit:
        raise HTTPException(429, f"Monthly AI limit of {s.ai_monthly_limit} requests reached")
    enforce_rate(db, ws)
    cfg = resolve_cfg(db, ws)
    turns = [{"role": m.role, "content": m.content} for m in body.messages[-10:]]
    while turns and turns[0]["role"] != "user":  # a conversation must start with the person
        turns.pop(0)
    try:
        reply, usage = llm.chat(GUIDE, turns, cfg)
    except llm.LLMNotConfigured as e:
        raise HTTPException(503, str(e))
    except llm.LLMError as e:
        u = e.usage or {}
        pv, md = who(cfg, u)
        db.add(AiUsage(workspace_id=ws, user_id=user.id, model=md, provider=pv, action="help_chat", input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0), status="failed"))
        db.commit()
        raise HTTPException(502, str(e))
    pv, md = who(cfg, usage)
    db.add(AiUsage(workspace_id=ws, user_id=user.id, model=md, provider=pv, action="help_chat", input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"], status="success"))
    db.commit()
    return {"reply": reply[:4000] or "I could not find an answer. Please try asking in a different way.", "provider": pv, "model": md}
