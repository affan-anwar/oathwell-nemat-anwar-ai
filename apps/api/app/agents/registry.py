from app.agents import specialists as s
from app.agents.orchestrator import SuperAgent

AGENTS = {a.name: a for a in (SuperAgent(), s.Research(), s.Strategy(), s.CampaignPlanner(), s.Content(), s.Seo(), s.Social(), s.Analytics(), s.Optimization())}
