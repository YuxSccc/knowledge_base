import assert from "node:assert/strict";
import { test } from "node:test";
import { item, openConsole, result } from "./browser.mjs";

test("navigate all six pages, read a note, and open saved evidence", async t => {
  const page = await openConsole(t, "library");
  await page.getByText(item.title, { exact: true }).click();
  await page.getByText("Note body").waitFor();
  for (const [tab, selector] of [["Search", ".full-text-form"], ["Add", ".add-panel"], ["Series", ".management-workspace"],
    ["Settings", ".settings-workspace"], ["Ask", ".history-row"]]) {
    await page.locator(".nav").getByText(tab, { exact: true }).click();
    await page.locator(selector).first().waitFor();
  }
  await page.locator(".history-row").getByText(result.query, { exact: true }).click();
  await page.getByText("Saved evidence").click();
  await page.getByText("Note body").waitFor();
});

test("Series editing locks the selected ID and updates that definition", async t => {
  const writes = [];
  const page = await openConsole(t, "series", {
    "/api/series": { series: [{ id: "weekly", name: "Weekly" }, { id: "daily", name: "Daily" }] },
    "/api/series/daily": req => {
      writes.push([req.method(), req.postDataJSON()]);
      return {};
    },
  });
  await page.locator(".series-row").getByText("Daily", { exact: true }).click();
  const id = page.getByLabel("Series ID");
  assert.equal(await id.inputValue(), "daily");
  assert.equal(await id.isEditable(), false);
  await page.getByLabel("Name", { exact: true }).fill("Edited daily");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await page.getByText("Series 已保存。").waitFor();
  assert.equal(writes.length, 1);
  assert.equal(writes[0][0], "PUT");
  assert.equal(writes[0][1].series_id, "daily");
  assert.equal(writes[0][1].name, "Edited daily");
});

test("Series creation keeps the draft on a conflict and lets the user correct its ID", async t => {
  const page = await openConsole(t, "series");
  const writes = [];
  await page.route("**/api/series", route => {
    const req = route.request();
    if (req.method() === "GET") return route.fallback();
    writes.push([req.method(), req.postDataJSON()]);
    if (writes.length === 1) return route.fulfill({ status: 409, json: { detail: "weekly already exists" } });
    return route.fulfill({ json: {} });
  });
  await page.getByRole("button", { name: "New Series" }).click();
  const dialog = page.locator(".modal-card");
  const id = dialog.getByLabel("Series ID");
  const name = dialog.getByLabel("Name", { exact: true });
  const create = dialog.getByRole("button", { name: "Create" });
  await id.fill("weekly");
  await name.fill("My draft");
  await create.click();
  await dialog.getByText(/weekly already exists/).waitFor();
  assert.equal(await id.inputValue(), "weekly");
  assert.equal(await name.inputValue(), "My draft");
  await id.fill("weekly2");
  await create.click();
  await dialog.waitFor({ state: "hidden" });
  assert.deepEqual(writes.map(([method, row]) => [method, row.series_id, row.name]),
    [["POST", "weekly", "My draft"], ["POST", "weekly2", "My draft"]]);
});

const settings = [
  ["KB_LLM_MODEL", "qwen3.8-flash", "LLM"], ["KB_LLM_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1", "LLM"],
  ["KB_LLM_API_KEY", "", "LLM", "database"], ["KB_CODEX_MODEL", "gpt-6.2-sol", "Normalize"],
  ["KB_CODEX_REASONING_EFFORT", "high", "Normalize"], ["KB_NORMALIZE_BACKEND", "codex_subagent", "Normalize"],
  ["KB_ANSWER_BACKEND", "codex_subagent", "Answer"], ["KB_ANSWER_MODEL", "qwen3.8-flash", "Answer"],
  ["KB_ANSWER_TIMEOUT_SECONDS", "180", "Answer", "database"], ["KB_EMBEDDING_DIMENSION", "1024", "Embedding"],
  ["KB_VISUAL_VISION_MODEL", "qwen3.7-flash", "Visual"], ["KB_VISUAL_FRAME_SELECTION_MODEL", "qwen3.7-flash", "Visual"],
].map(([key, value, group, source = "default"]) =>
  ({ key, value, group, label: key, source, is_secret: key.endsWith("_KEY"), has_value: true }));

test("Settings previews shared models and saves edits and resets across sections together", async t => {
  const writes = [];
  const page = await openConsole(t, "settings", {
    "/api/settings": req => {
      if (req.method() === "GET") return { settings };
      writes.push([req.method(), req.postDataJSON()]);
      return {};
    },
  });
  const field = key => page.locator('[data-setting="' + key + '"]');
  const task = id => page.locator('[data-task="' + id + '"] output');
  await field("KB_CODEX_MODEL").locator("input").fill("gpt-6.3-astra");
  assert.match(await task("answer").innerText(), /gpt-6.3-astra/);
  assert.match(await task("normalize").innerText(), /gpt-6.3-astra/);
  await field("KB_ANSWER_BACKEND").locator("select").selectOption("openai_compatible");
  await field("KB_LLM_MODEL").locator("input").fill("qwen3.7-plus");
  assert.equal(await task("answer").innerText(), "qwen3.7-plus");
  assert.equal(await task("query").innerText(), "qwen3.7-plus");
  assert.equal(await field("KB_EMBEDDING_DIMENSION").isVisible(), false);
  await page.locator("summary").filter({ hasText: "Advanced" }).click();
  await field("KB_ANSWER_TIMEOUT_SECONDS").getByText("Reset").click();
  assert.equal(writes.length, 0);
  await page.getByRole("button", { name: /Save changes/ }).click();
  await page.getByRole("status").filter({ hasText: "Saved" }).waitFor();
  assert.deepEqual(writes, [["PUT", { changes: {
    KB_CODEX_MODEL: "gpt-6.3-astra", KB_ANSWER_BACKEND: "openai_compatible", KB_LLM_MODEL: "qwen3.7-plus",
    KB_ANSWER_TIMEOUT_SECONDS: null,
  } }]]);
});

test("Ask keeps Evidence visible while diagnostics and the unopened note stay out of the way", async t => {
  const page = await openConsole(t, "ask");
  await page.locator(".history-row").getByText(result.query, { exact: true }).click();
  const excerpt = page.getByText("Saved evidence");
  await excerpt.waitFor();
  assert.equal(await page.getByText("Selected Normalized Note").isVisible(), false);
  assert.equal(await page.getByText("Retrieval", { exact: true }).isVisible(), false);
  assert.equal(await page.getByText("Schema", { exact: true }).isVisible(), false);
  await page.getByText("Diagnostics", { exact: true }).click();
  await page.getByText("Grouped hits", { exact: false }).waitFor();
  await page.getByText("Schema", { exact: true }).waitFor();
  await excerpt.click();
  await page.getByText("Note body").waitFor();
  await page.locator(".history-row").getByText(result.query, { exact: true }).click();
  await page.getByText("Note body").waitFor({ state: "hidden" });
});

test("desktop and narrow layouts keep navigation and Library controls in view", async t => {
  const page = await openConsole(t, "settings", { "/api/settings": { settings } });
  await page.locator(".model-fields").waitFor();
  const fits = async selector => {
    const fitsViewport = await page.locator(selector).first().evaluate(el =>
      el.getBoundingClientRect().right <= window.innerWidth && document.body.scrollWidth <= window.innerWidth);
    assert.equal(fitsViewport, true, selector);
  };
  await page.setViewportSize({ width: 905, height: 720 });
  assert.ok(await page.locator(".topbar").evaluate(el => el.scrollWidth <= el.clientWidth),
    "the sixth navigation button must not overflow the top bar");
  await page.setViewportSize({ width: 390, height: 844 });
  await fits(".nav");
  await fits(".settings-section");
  await page.locator(".nav").getByText("Library").click();
  await page.locator(".library-row").waitFor();
  await fits(".library-pages");
  await fits(".library-filters select:last-child");
  await page.setViewportSize({ width: 1281, height: 800 });
  await page.locator(".nav").getByText("Ask").click();
  await page.locator(".history-row").waitFor();
  await fits(".debug-panel");
});

test("an invalid advanced setting keeps the draft and shows the server error in the viewport", async t => {
  const page = await openConsole(t, "settings", { "/api/settings": { settings } });
  await page.setViewportSize({ width: 390, height: 680 });
  await page.locator("summary").filter({ hasText: "Advanced" }).click();
  const field = page.locator('[data-setting="KB_ANSWER_TIMEOUT_SECONDS"] input');
  await field.fill("180秒");
  await page.route("**/api/settings", route => route.fulfill({
    status: 400, json: { detail: "KB_ANSWER_TIMEOUT_SECONDS must be a whole number" },
  }));
  await page.getByRole("button", { name: /Save changes/ }).click();
  const error = page.getByRole("alert");
  await error.waitFor();
  assert.match(await error.innerText(), /KB_ANSWER_TIMEOUT_SECONDS/);
  assert.equal(await field.inputValue(), "180秒");
  assert.equal(await error.evaluate(el => el.getBoundingClientRect().top >= 0 && el.getBoundingClientRect().bottom <= innerHeight), true);
});
