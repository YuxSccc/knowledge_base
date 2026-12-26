import assert from "node:assert/strict";
import { after, before } from "node:test";
import { chromium } from "playwright";
import { build } from "vite";

// Serve an in-memory production build. No request in this suite can reach the user's KB.
let browser;
const files = new Map();
before(async () => {
  const { output } = await build({ logLevel: "error", build: { write: false } });
  for (const file of output) {
    const contentType = file.fileName.endsWith(".js") ? "text/javascript"
      : file.fileName.endsWith(".css") ? "text/css" : "text/html";
    files.set("/" + file.fileName, { contentType, body: file.code ?? file.source });
  }
  browser = await chromium.launch();
});
after(() => browser?.close());

export const item = { item_id: "sample", title: "Test note", creator: "Alex", published_at: "2026-12-01",
  source_type: "pdf_document", topic_card_count: 1, health_status: "ok", normalized_status: "succeeded" };
export const result = { query: "Test query", answer_markdown: "Answer [E1]", schema: { mode: "topic_summary" },
  citations: [{ ...item, id: "E1", summary: "Saved evidence", card_index: 1, topic: "Pricing" }],
  retrieval: { hits: [], grouped_hits: [], bm25_hits: [], vector_hits: [] } };
export const fixtures = {
  "/api/items": { items: [item], creators: ["Alex"], source_types: ["pdf_document"],
    source_labels: { pdf_document: "PDF" }, organizations: ["Example"],
    counts: { all: 1, ok: 1, warn: 0, error: 0 }, total: 1, page: 1, page_size: 50, total_items: 1, total_cards: 1 },
  "/api/items/sample": { item, normalized: { note_json: { doc_summary: "Note body" } } },
  "/api/ask-history": { history: [{ history_id: "1", query: result.query, created_at: "2026-12-01", result }] },
  "/api/subscriptions": { subscriptions: [] },
  "/api/series": { series: [] }, "/api/add-presets": { presets: [] }, "/api/add-jobs": { jobs: [] },
  "/api/settings": { settings: [] }, "/api/auth/bilibili/status": {}, "/api/auth/zsxq/status": {},
};

export async function openConsole(t, tab, overrides = {}) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(4000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname === "/" ? "/index.html" : url.pathname;
    if (files.has(path)) return route.fulfill(files.get(path));
    if (!path.startsWith("/api/")) return route.fulfill({ status: 204 });
    const handler = overrides[path] ?? fixtures[path];
    if (!handler) {
      errors.push("Unhandled API request " + path);
      return route.fulfill({ status: 404 });
    }
    const json = typeof handler === "function" ? await handler(request, url) : handler;
    await route.fulfill({ json });
  });
  await page.goto("http://kb.test/#" + tab);
  return page;
}
