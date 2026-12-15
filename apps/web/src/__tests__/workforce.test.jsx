import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setToken } from "../api.js";
import { mockApi, show } from "./helpers.jsx";

// MOCKED API: these tests prove the screens call the right routes with the right bodies and show the states they are given.
// They do not prove the backend. The real stack is verified separately in a real browser.
const OV = (over = {}) => ({
  agents: ["super", "research", "strategy", "campaign", "content", "seo", "social", "analytics", "optimization"].map((n) => ({ name: n, label: `${n[0].toUpperCase()}${n.slice(1)} Agent`, responsibility: `Does the ${n} work.`, tools: n === "research" ? [] : ["tool_a"], critical: true, enabled: true, counts: n === "research" ? { SUCCEEDED: 2, FAILED: 1 } : {}, retries: n === "research" ? 3 : 0, tokens: 0, running: n === "seo" ? { task_id: "t3", title: "Audit the drafts", goal_id: "g1", started_at: "2026-11-10T10:00:00" } : null, last_run_at: null, last_error: n === "social" ? { error: "AI provider returned HTTP 500", at: null } : null })),
  worker: { alive: true, agents_beat_age_seconds: 4, scheduler_beat_age_seconds: 4 }, queue: { pending: 1, blocked: 2, running: 1, failed: 1 }, goals: { RUNNING: 1 }, paused: false, ...over,
});
const goal = (status, over = {}) => ({ id: "g1", goal: "Launch our new running shoe range and build awareness among local runners", status, error: null, plan: {}, summary: status === "AWAITING_REVIEW" ? { human_gate: "Drafts are in review. Nothing is published until a person approves the exact version.", document_ids: ["d1"], campaign_id: "c1" } : null, token_budget: 60000, tokens_used: 1600, max_tasks: 16, created_by: "u1", created_at: "2026-11-10T10:00:00", finished_at: null, tasks: { SUCCEEDED: 1, FAILED: 1, PENDING: 1 }, progress: { done: 2, total: 3 }, ...over });
const task = (id, agent, status, over = {}) => ({ id, step: agent, agent, title: `Title of ${agent}`, status, critical: true, priority: 50, depends_on: [], attempts: 1, max_attempts: 3, run_after: null, error: null, tokens: 200, started_at: null, finished_at: null, duration_seconds: 2.5, locked_by: null, runs: [], result: {}, ...over });
const DETAIL = (status = "AWAITING_REVIEW") => ({
  ...goal(status), task_list: [task("t1", "research", "SUCCEEDED"), task("t2", "social", "FAILED", { attempts: 3, error: "AI provider returned HTTP 500", depends_on: ["content"] }), task("t3", "seo", "PENDING", { attempts: 0, duration_seconds: null, tokens: 0 })],
  messages: [{ id: "m1", task_id: null, sender: "human", recipient: "super", kind: "goal", content: { goal: "Launch our new running shoe range" }, created_at: "2026-11-10T10:00:00" },
             { id: "m2", task_id: "t1", sender: "research", recipient: "super", kind: "result", content: { attempt: 1, summary: { opportunities: "1 item(s)" } }, created_at: "2026-11-10T10:00:01" },
             { id: "m3", task_id: "t2", sender: "social", recipient: "super", kind: "error", content: { attempt: 3, error: "AI provider returned HTTP 500", retryable: true }, created_at: "2026-11-10T10:00:02" }],
  documents: [{ id: "d1", title: "Why Comfortable Running Shoes Matter", kind: "blog", status: "review" }], campaign: { id: "c1", name: "Running Shoe Launch", status: "DRAFT" }, artifacts: ["research"],
});
const stack = (status = "AWAITING_REVIEW", ov = OV()) => ({ "/workspaces/w1/agents/goals/g1": { body: DETAIL(status) }, "/workspaces/w1/agents/goals": { body: [goal(status)] }, "/workspaces/w1/agents/overview": { body: ov } });

beforeEach(() => { sessionStorage.clear(); localStorage.clear(); document.documentElement.setAttribute("data-theme", "dark"); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const open = async (over, role = "owner") => { setToken("t"); const calls = mockApi(over, role); show("/agent"); await screen.findByRole("heading", { name: "Super Agent Console" }); return calls; };

describe("Super Agent Console", () => {
  it("shows an empty workforce honestly: the worker is not running and there are no goals", async () => {
    await open();
    expect(screen.getByText("Worker: not running")).toBeTruthy();
    expect(screen.getByText(/Tasks wait in the queue until the worker is started/)).toBeTruthy();
    expect(screen.getByText("No goals yet")).toBeTruthy();
    expect(screen.getAllByRole("switch").length).toBe(9); // one real switch per agent
  });

  it("sends a goal with the chosen limits to the real route", async () => {
    const calls = await open();
    const send = screen.getByRole("button", { name: "Send to the Super Agent" });
    expect(send.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Marketing goal"), { target: { value: "Grow awareness of our new shoe range" } });
    fireEvent.change(screen.getByLabelText("Blog posts"), { target: { value: "3" } });
    fireEvent.change(screen.getByLabelText("Social posts"), { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Send to the Super Agent" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.p === "/workspaces/w1/agents/goals")).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === "POST" && c.p.endsWith("/agents/goals")).body)).toEqual({ goal: "Grow awareness of our new shoe range", blog_posts: 3, social_posts: 0 });
  });

  it("a viewer can watch but has no goal form, no switches and no retry button", async () => {
    await open(stack(), "viewer");
    expect(screen.getByText(/can watch the workforce but cannot send it goals/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Send to the Super Agent" })).toBeNull();
    expect(screen.queryAllByRole("switch").length).toBe(0);
    expect(await screen.findByText("Title of social")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("shows real task progress, attempts, errors, messages and the drafts waiting for a person", async () => {
    await open(stack());
    const detail = await screen.findByRole("region", { name: "Goal details" });
    expect(within(detail).getByText("awaiting review")).toBeTruthy();
    expect(within(detail).getByText(/Waiting for a person/)).toBeTruthy();
    expect(within(detail).getByText(/Nothing is published until a person approves the exact version/)).toBeTruthy();
    expect(within(detail).getByText("3/3")).toBeTruthy();                      // attempts x of y
    expect(within(detail).getAllByText(/AI provider returned HTTP 500/).length).toBeGreaterThan(0);
    expect(within(detail).getByRole("link", { name: "Why Comfortable Running Shoes Matter" }).getAttribute("href")).toBe("/content?doc=d1");
    expect(within(detail).getByText("Running Shoe Launch")).toBeTruthy();
    const log = within(detail).getByRole("region", { name: "Agent messages" });
    expect(within(log).getByText(/Goal received/)).toBeTruthy();
    expect(within(log).getByText(/research finished \(attempt 1\)/)).toBeTruthy();
    expect(within(log).getByText(/social failed \(attempt 3\)/)).toBeTruthy();
    expect(screen.getByText(/Working: Audit the drafts/)).toBeTruthy();         // an agent that is running right now
    expect(screen.getByText(/Last error: AI provider returned HTTP 500/)).toBeTruthy();
    expect(screen.getByText("Worker: running")).toBeTruthy();
  });

  it("Retry and Cancel appear only for the right task states and call the right routes", async () => {
    const calls = await open(stack());
    await screen.findByText("Title of social");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.p === "/workspaces/w1/agents/tasks/t2/retry")).toBe(true));
    expect(screen.getAllByRole("button", { name: "Retry" }).length).toBe(1);   // only the FAILED task
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));            // only the waiting task
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.p === "/workspaces/w1/agents/tasks/t3/cancel")).toBe(true));
  });

  it("the pause switch calls pause, and resume for an agent that is already paused", async () => {
    const paused = OV(); paused.agents[2].enabled = false;
    const calls = await open(stack("RUNNING", paused));
    fireEvent.click(screen.getByRole("switch", { name: "Research Agent enabled" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.p === "/workspaces/w1/agents/research/pause")).toBe(true));
    fireEvent.click(screen.getByRole("switch", { name: "Strategy Agent enabled" }));
    await waitFor(() => expect(calls.some((c) => c.p === "/workspaces/w1/agents/strategy/resume")).toBe(true));
  });

  it("cancelling a goal needs a confirmation first", async () => {
    const calls = await open(stack("RUNNING"));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel this goal" }));
    const dlg = await screen.findByRole("dialog", { name: "Cancel this goal?" });
    expect(calls.some((c) => c.p.endsWith("/goals/g1/cancel"))).toBe(false);
    fireEvent.click(within(dlg).getByRole("button", { name: "Cancel goal" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.p === "/workspaces/w1/agents/goals/g1/cancel")).toBe(true));
  });

  it("a failed goal shows the real reason", async () => {
    await open({ ...stack("FAILED"), "/workspaces/w1/agents/goals/g1": { body: { ...DETAIL("FAILED"), error: "The research agent failed on “Research”: HTTP 500" } } });
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getAllByText(/The research agent failed/).length).toBeGreaterThan(0);
  });

  it("an API failure is shown with a retry, not hidden", async () => {
    setToken("t"); mockApi({ "/workspaces/w1/agents/overview": { status: 500, body: {} } }); show("/agent");
    expect(await screen.findByRole("button", { name: "Try again" })).toBeTruthy();
  });
});

describe("Chatbot", () => {
  const opened = async (over, role = "owner") => { setToken("t"); const calls = mockApi(over, role); show("/"); fireEvent.click(await screen.findByRole("button", { name: "Chatbot" })); await screen.findByRole("complementary", { name: "Chatbot" }); return calls; };

  it("is closed until opened, then offers example questions and says what it cannot do", async () => {
    setToken("t"); mockApi(); show("/");
    await screen.findByRole("button", { name: "Chatbot" });
    expect(screen.queryByRole("complementary", { name: "Chatbot" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Chatbot" }));
    expect(await screen.findByText(/It cannot change anything and cannot see your campaigns/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "How does approval work?" })).toBeTruthy();
  });

  it("sends the conversation to the real route and shows the reply", async () => {
    const calls = await opened({ "/workspaces/w1/assistant/chat": { body: { reply: "Open Integrations and choose Connect WordPress.", provider: "openai", model: "m" } } });
    fireEvent.click(screen.getByRole("button", { name: "How do I connect WordPress?" }));
    expect(await screen.findByText("Open Integrations and choose Connect WordPress.")).toBeTruthy();
    expect(JSON.parse(calls.find((c) => c.p === "/workspaces/w1/assistant/chat").body)).toEqual({ messages: [{ role: "user", content: "How do I connect WordPress?" }] });
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "And approvals?" } });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(calls.filter((c) => c.p.endsWith("/assistant/chat")).length).toBe(2));
    expect(JSON.parse(calls.filter((c) => c.p.endsWith("/assistant/chat"))[1].body).messages.map((m) => m.role)).toEqual(["user", "assistant", "user"]);
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(screen.getByText(/Ask a question, or try one of these/)).toBeTruthy();
  });

  it("will not send an empty question", async () => {
    const calls = await opened();
    expect(screen.getByRole("button", { name: "Send" }).disabled).toBe(true);
    expect(calls.some((c) => c.p.endsWith("/assistant/chat"))).toBe(false);
  });

  it("when the AI is not set up, the Owner is told where to fix it and others are told who can", async () => {
    const no = { "/workspaces/w1/assistant/chat": { status: 503, body: { detail: "AI is not set up. Add an API key in Owner Console > AI Providers" } } };
    await opened(no);
    fireEvent.click(screen.getByRole("button", { name: "How does approval work?" }));
    const link = await screen.findByRole("link", { name: /Owner Console → AI Providers/ });
    expect(link.getAttribute("href")).toBe("/owner");
    cleanup(); vi.unstubAllGlobals();
    await opened(no, "viewer");
    fireEvent.click(screen.getByRole("button", { name: "How does approval work?" }));
    expect(await screen.findByText(/Ask the workspace Owner to add an API key/)).toBeTruthy();
  });

  it("shows a provider error as it is", async () => {
    await opened({ "/workspaces/w1/assistant/chat": { status: 502, body: { detail: "AI provider returned HTTP 500" } } });
    fireEvent.click(screen.getByRole("button", { name: "How does approval work?" }));
    expect(await screen.findByText("AI provider returned HTTP 500")).toBeTruthy();
  });
});

describe("AI provider key box (Owner Console)", () => {
  const SECRET = "sk-test-THIS-MUST-NEVER-BE-SHOWN-123456";
  const tab = async (over) => { setToken("t"); const calls = mockApi(over); show("/owner"); fireEvent.click(await screen.findByRole("tab", { name: "AI Providers" })); await screen.findByLabelText("OpenAI API key"); return calls; };

  it("is a password field, enabled only for a plausible key, and links to the provider's key page", async () => {
    await tab();
    const input = screen.getByLabelText("OpenAI API key");
    expect(input.getAttribute("type")).toBe("password");
    expect(screen.getByRole("button", { name: "Connect" }).disabled).toBe(true);
    fireEvent.change(input, { target: { value: "short" } });
    expect(screen.getByRole("button", { name: "Connect" }).disabled).toBe(true);
    fireEvent.change(input, { target: { value: SECRET } });
    expect(screen.getByRole("button", { name: "Connect" }).disabled).toBe(false);
    const a = screen.getByRole("link", { name: /Get a key from OpenAI/ });
    expect(a.getAttribute("href")).toBe("https://platform.openai.com/api-keys"); expect(a.getAttribute("rel")).toContain("noopener");
  });

  it("sends the key once, then clears the field and never prints it", async () => {
    const calls = await tab({ "/workspaces/w1/ai/providers/openai/key": { body: { saved: true, test: { ok: true, model_count: 3, models: [] }, auto_config: { provider: "openai", model: "gpt-main" } } } });
    fireEvent.change(screen.getByLabelText("OpenAI API key"), { target: { value: SECRET } });
    fireEvent.click(screen.getByRole("button", { name: "Connect" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT" && c.p === "/workspaces/w1/ai/providers/openai/key")).toBe(true));
    expect(JSON.parse(calls.find((c) => c.method === "PUT" && c.p.endsWith("/key")).body)).toEqual({ api_key: SECRET });
    await waitFor(() => expect(screen.getByLabelText("OpenAI API key").value).toBe(""));
    expect(await screen.findByText(/OpenAI is connected. 3 models are available. Using gpt-main/)).toBeTruthy();
    expect(document.body.textContent.includes(SECRET)).toBe(false);
  });

  it("shows the provider's real rejection and keeps nothing", async () => {
    await tab({ "/workspaces/w1/ai/providers/openai/key": { body: { saved: false, test: { ok: false, error: "The provider rejected the API key (HTTP 401)" }, auto_config: null } } });
    fireEvent.change(screen.getByLabelText("OpenAI API key"), { target: { value: SECRET } });
    fireEvent.click(screen.getByRole("button", { name: "Connect" }));
    expect(await screen.findByText("The provider rejected the API key (HTTP 401)")).toBeTruthy();
    expect(screen.queryByText(/Saved key ending/)).toBeNull();
  });

  it("a saved key shows only its last four characters and can be removed after confirming", async () => {
    const saved = { providers: [{ provider: "openai", label: "OpenAI", env: "OPENAI_API_KEY", get_key_url: "https://platform.openai.com/api-keys", key_configured: true, key_source: "saved", key_hint: "…abcd", connected: true, last_test_at: null, last_ok_at: null, last_error: null, models: ["gpt-main"] }], config: null, note: "n" };
    const calls = await tab({ "/workspaces/w1/ai/providers": { body: saved } });
    expect(screen.getByText("…abcd")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Remove key" }));
    const dlg = await screen.findByRole("dialog", { name: "Remove the OpenAI key?" });
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    fireEvent.click(within(dlg).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.p === "/workspaces/w1/ai/providers/openai/key")).toBe(true));
  });
});

describe("small fixes", () => {
  it("the sign-in page no longer shows the old sentence", async () => {
    mockApi(); show("/");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeTruthy();
    expect(document.body.textContent.includes("Nothing is published without your approval")).toBe(false);
  });
  it("the new-campaign time zone starts as the person's own zone", async () => {
    setToken("t"); mockApi(); show("/campaigns?new=1");
    const sel = await screen.findByLabelText("Time zone");
    const here = Intl.DateTimeFormat().resolvedOptions().timeZone;
    expect(sel.value).toBe(Array.from(sel.options).some((o) => o.value === here) ? here : "UTC");
  });
});
