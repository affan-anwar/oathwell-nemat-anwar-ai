import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setToken } from "../api.js";
import { mockApi, show } from "./helpers.jsx";

// MOCKED API: these tests prove the screens call the right routes and show the data and states they are given. They do not prove the backend dates.
// The backend dates are proven in apps/api/tests/test_festivals.py.
afterEach(() => { cleanup(); vi.unstubAllGlobals(); delete window.SpeechRecognition; });

const CATS = ["islamic", "hindu", "christian", "sikh", "buddhist", "jain", "national", "international"].map((id) => ({ id, label: id[0].toUpperCase() + id.slice(1) }));
const ev = (key, name, date, category, confidence, over = {}) => ({ id: `${key}-${date.slice(0, 4)}`, key, name, date, end_date: null, category, religion: category, region: "India", description: `About ${name}.`, confidence, source: confidence === "confirmed" ? "Fixed calendar date" : "Tabular Islamic calendar", note: confidence === "estimated" ? "The real date follows moon sighting. It can be one or two days later." : "", ...over });
const iso = (d) => new Date(d).toISOString().slice(0, 10);
const FEST = (extra = []) => ({ year: 2026, categories: CATS, coverage: { note: "Fixed days cover 1900 to 2099.", legend: { confirmed: "A fixed or computed calendar date.", estimated: "Calculated and can differ by a day or two." } }, not_included: [{ name: "Losar", reason: "Tradition-specific." }],
  events: [ev("eid", "Eid al-Fitr", "2026-03-20", "islamic", "estimated"), ev("womens", "International Women's Day", "2026-03-08", "international", "confirmed"), ...extra] });
const open = async (over = {}) => {
  setToken("t"); const calls = mockApi({ "/workspaces/w1/festivals": { body: FEST(over.extra) }, ...(over.api || {}) }); show("/calendar");
  await screen.findByText("Occasions calendar");
  fireEvent.change(screen.getByLabelText("Year"), { target: { value: "2026" } });
  fireEvent.change(screen.getByLabelText("Month"), { target: { value: "2" } });
  return calls;
};
const cellOf = (day) => screen.getAllByText(String(day), { selector: "b" }).map((b) => b.parentElement)[0];

describe("Festival calendar", () => {
  it("puts each festival in its day cell and marks an estimated date as estimated", async () => {
    await open();
    const eid = await screen.findByRole("button", { name: "Eid al-Fitr" });
    expect(within(cellOf(20)).getByRole("button", { name: "Eid al-Fitr" })).toBe(eid);
    expect(eid.title).toMatch(/estimated date/);
    expect(within(cellOf(8)).getByRole("button", { name: "International Women's Day" }).title).not.toMatch(/estimated/);
  });

  it("asks the festival route for the year being viewed and shows the legend as category buttons", async () => {
    const calls = await open();
    await screen.findByRole("button", { name: "Eid al-Fitr" });
    expect(calls.some((c) => c.p === "/workspaces/w1/festivals?year=2026")).toBe(true);
    const group = screen.getByRole("group", { name: "Filter by category" });
    expect(within(group).getAllByRole("button").length).toBe(8);
  });

  it("hides and shows a category when its button is toggled", async () => {
    await open();
    await screen.findByRole("button", { name: "Eid al-Fitr" });
    const islamic = within(screen.getByRole("group", { name: "Filter by category" })).getByRole("button", { name: "Islamic" });
    expect(islamic.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(islamic);
    expect(islamic.getAttribute("aria-pressed")).toBe("false");
    expect(screen.queryByRole("button", { name: "Eid al-Fitr" })).toBeNull();
    expect(screen.getByRole("button", { name: "International Women's Day" })).toBeTruthy();
    fireEvent.click(islamic);
    expect(await screen.findByRole("button", { name: "Eid al-Fitr" })).toBeTruthy();
  });

  it("narrows by search text and by confirmed dates only", async () => {
    await open();
    await screen.findByRole("button", { name: "Eid al-Fitr" });
    fireEvent.change(screen.getByLabelText("Search festivals"), { target: { value: "women" } });
    expect(screen.queryByRole("button", { name: "Eid al-Fitr" })).toBeNull();
    fireEvent.change(screen.getByLabelText("Search festivals"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Date status"), { target: { value: "confirmed" } });
    expect(screen.queryByRole("button", { name: "Eid al-Fitr" })).toBeNull();
    expect(screen.getByRole("button", { name: "International Women's Day" })).toBeTruthy();
  });

  it("opens the details of an estimated date with the reason it can differ, and real next steps", async () => {
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "Eid al-Fitr" }));
    expect(await screen.findByText("Estimated date")).toBeTruthy();
    expect(screen.getByText(/real date follows moon sighting/)).toBeTruthy();
    expect(screen.getByText(/Friday,? 20 March 2026/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Create a campaign" }).getAttribute("href")).toBe("/campaigns?new=1");
    expect(screen.getByRole("link", { name: "Generate content" }).getAttribute("href")).toBe("/content?focus=generate");
  });

  it("shows a confirmed date as confirmed, with no estimate note", async () => {
    await open();
    fireEvent.click(await screen.findByRole("button", { name: "International Women's Day" }));
    expect(await screen.findByText("Confirmed date")).toBeTruthy();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("lists a whole year grouped by month in the list view", async () => {
    await open();
    await screen.findByRole("button", { name: "Eid al-Fitr" });
    fireEvent.click(screen.getByRole("button", { name: "List" }));
    expect(screen.getByRole("heading", { name: "March 2026" })).toBeTruthy();
    const all = screen.getByLabelText("All festivals in 2026");
    expect(within(all).getByText("Eid al-Fitr")).toBeTruthy();
    expect(within(all).getAllByText("estimated").length).toBe(1);
  });

  it("collapses a crowded day into a '+N more' button that lists every festival that day", async () => {
    await open({ extra: [ev("a", "Fest A", "2026-03-20", "hindu", "estimated"), ev("b", "Fest B", "2026-03-20", "sikh", "estimated")] });
    fireEvent.click(await screen.findByRole("button", { name: "+1 more" }));
    expect(await screen.findByRole("button", { name: /Fest B/ })).toBeTruthy();
  });

  it("lists the next festivals, nearest first, and flags estimated ones", async () => {
    const soon = iso(Date.now() + 5 * 864e5);
    await open({ extra: [ev("soon", "Soon Festival", soon, "hindu", "estimated")] });
    const panel = await screen.findByRole("region", { name: "Upcoming festivals" });
    // the mock answers the current-year and next-year requests with the same list, so the row can appear twice here. Real years return different events
    expect((await within(panel).findAllByText("Soon Festival")).length).toBeGreaterThan(0);
    expect(within(panel).getAllByText(/in 5 days \(est\.\)/).length).toBeGreaterThan(0);
  });

  it("no longer shows the old time zone and moon-sighting banner, and still shows the Hijri date", async () => {
    await open();
    expect(screen.queryByText(/Times are shown in your browser's time zone/)).toBeNull();
    expect(screen.getByText(/AH$/)).toBeTruthy();
  });

  it("says festival data starts in 1900 and does not ask for a year it does not have", async () => {
    const calls = await open();
    fireEvent.change(screen.getByLabelText("Year"), { target: { value: "1850" } });
    expect(await screen.findByText(/Festival dates are available from 1900 to 2099/)).toBeTruthy();
    expect(calls.some((c) => c.p.includes("festivals?year=1850"))).toBe(false);
  });

  it("explains what the dates mean and what is left out, without a warning banner", async () => {
    await open();
    await screen.findByRole("button", { name: "Eid al-Fitr" });
    fireEvent.click(screen.getByText("About these dates"));
    expect(screen.getByText(/Calculated and can differ by a day or two/)).toBeTruthy();
    expect(screen.getByText(/Losar/)).toBeTruthy();
  });

  it("shows a clear error when festivals cannot be loaded, and keeps the rest of the page", async () => {
    await open({ api: { "/workspaces/w1/festivals": { status: 500, body: { detail: "Festival service down" } } } });
    expect(await screen.findByText(/Festival service down/)).toBeTruthy();
    expect(screen.getByText("Scheduled this month")).toBeTruthy();
  });
});

describe("Chatbot", () => {
  it("is called Chatbot, has one Refresh button instead of Clear and Close, and closes with Escape", async () => {
    setToken("t"); mockApi({ "/workspaces/w1/assistant/chat": { body: { reply: "Hello there.", provider: "openai", model: "m" } } }); show("/");
    fireEvent.click(await screen.findByRole("button", { name: "Chatbot" }));
    const panel = await screen.findByRole("complementary", { name: "Chatbot" });
    expect(within(panel).queryByRole("button", { name: "Clear" })).toBeNull();
    expect(within(panel).queryByRole("button", { name: "Close" })).toBeNull();
    fireEvent.click(within(panel).getByRole("button", { name: "How does approval work?" }));
    expect(await within(panel).findByText("Hello there.")).toBeTruthy();
    fireEvent.click(within(panel).getByRole("button", { name: "Refresh" }));
    expect(within(panel).getByText(/Ask a question, or try one of these/)).toBeTruthy();
    expect(within(panel).queryByText("Hello there.")).toBeNull();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("complementary", { name: "Chatbot" })).toBeNull());
  });
});

describe("Menu under the hamburger", () => {
  it("shows the account, quick-action and promo cards only while the menu is open", async () => {
    setToken("t"); mockApi(); show("/");
    await screen.findByRole("button", { name: "Toggle menu" });
    expect(screen.queryByText("Quick actions")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Toggle menu" }));
    expect(await screen.findByText("Quick actions")).toBeTruthy();
    expect(screen.getByText(/Powered by AI, approved by you/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Toggle menu" }).getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Toggle menu" }));
    expect(screen.queryByText("Quick actions")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Toggle menu" }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByText("Quick actions")).toBeNull();
  });

  it("closes when you click elsewhere on the page", async () => {
    setToken("t"); mockApi(); show("/");
    fireEvent.click(await screen.findByRole("button", { name: "Toggle menu" }));
    await screen.findByText("Quick actions");
    fireEvent.mouseDown(screen.getByRole("heading", { level: 1 }));
    await waitFor(() => expect(screen.queryByText("Quick actions")).toBeNull());
  });
});

describe("Search bar", () => {
  it("offers voice search only where the browser supports speech recognition", async () => {
    setToken("t"); mockApi(); show("/");
    await screen.findByLabelText("Search campaigns and content");
    expect(screen.queryByRole("button", { name: "Search by voice" })).toBeNull();
    expect(screen.getByLabelText("Search campaigns and content").getAttribute("placeholder")).toBe("Search...");
    cleanup(); vi.unstubAllGlobals();
    window.SpeechRecognition = class { start() { this.onresult({ results: [[{ transcript: "eid offers" }]] }); this.onend(); } };
    setToken("t"); mockApi(); show("/");
    fireEvent.click(await screen.findByRole("button", { name: "Search by voice" }));
    await waitFor(() => expect(screen.getByLabelText("Search campaigns and content").value).toBe("eid offers"));
  });

  it("reports a refused microphone instead of failing silently", async () => {
    window.SpeechRecognition = class { start() { this.onerror({ error: "not-allowed" }); this.onend(); } };
    setToken("t"); mockApi(); show("/");
    fireEvent.click(await screen.findByRole("button", { name: "Search by voice" }));
    expect(await screen.findByText(/Microphone permission was not given/)).toBeTruthy();
  });
});

describe("AI cost note", () => {
  const usage = (over) => ({ "/workspaces/w1/ai/usage": { body: { requests: 3, input_tokens: 10, output_tokens: 5, limit: 200, remaining: 197, by_provider: {}, estimated_cost: null, currency: "USD", cost_note: "Unavailable. Set AI_PRICES to see an estimate.", note: "n", ...over } } });
  it("is hidden when there is no estimate to explain", async () => {
    setToken("t"); mockApi(usage()); show("/agent");
    await screen.findByRole("heading", { name: "Agent Control Center" });
    await waitFor(() => expect(screen.getAllByText(/3/).length).toBeGreaterThan(0));
    expect(screen.queryByText(/Set AI_PRICES/)).toBeNull();
    cleanup(); vi.unstubAllGlobals(); setToken("t"); mockApi(usage()); show("/settings");
    await screen.findByRole("heading", { name: "Settings" });
    expect(screen.queryByText(/Set AI_PRICES/)).toBeNull();
  });
  it("is shown when there is an estimate, so it is never mistaken for a bill", async () => {
    setToken("t"); mockApi(usage({ estimated_cost: 0.42, cost_note: "Estimate from token counts and your prices. Not your provider bill." })); show("/agent");
    expect(await screen.findByText(/Not your provider bill/)).toBeTruthy();
  });
});
