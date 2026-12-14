import assert from "node:assert/strict";
import { test } from "node:test";
import { fixtures, item, openConsole } from "./browser.mjs";

const library = fixtures["/api/items"];

test("each tab requests only its own data and Series asks for facets with a single row", async t => {
  const calls = [];
  const page = await openConsole(t, "settings", {
    "/api/items": (_, url) => {
      calls.push("items " + url.searchParams.get("page_size"));
      return library;
    },
    "/api/ask-history": () => {
      calls.push("history");
      return fixtures["/api/ask-history"];
    },
  });
  const go = async (tab, selector) => {
    await page.locator(".nav").getByText(tab, { exact: true }).click();
    await page.locator(selector).first().waitFor();
  };
  await go("Add", ".add-panel");
  await go("Ask", ".history-row");
  assert.deepEqual(calls, ["history"]);
  await go("Series", ".management-workspace");
  await go("Library", ".library-row");
  assert.deepEqual(calls, ["history", "items 1", "items 50"]);
});

test("Library requests pages, searches all notes and keeps the filter when returning from detail", async t => {
  const queries = [];
  const page = await openConsole(t, "library", {
    "/api/items": (_, url) => {
      const query = Object.fromEntries(url.searchParams);
      queries.push(query);
      const title = query.q || (query.page === "2" ? "Later note" : item.title);
      return { ...library, page: Number(query.page || 1), items: [{ ...item, title }], total: query.q ? 1 : 51 };
    },
  });
  await page.getByText(item.title).waitFor();
  assert.equal(queries[0].page_size, "50");
  await page.getByRole("button", { name: "下一页" }).click();
  await page.getByText("Later note").waitFor();
  await page.getByRole("searchbox").fill("期权 & ETF");
  await page.getByText("期权 & ETF").click();
  await page.getByText("Note body").waitFor();
  await page.getByText("返回 Library", { exact: false }).click();
  assert.equal(await page.getByRole("searchbox").inputValue(), "期权 & ETF");
  assert.equal(queries.at(-1).page, "1");
  assert.equal(queries.at(-1).q, "期权 & ETF");
  assert.equal(await page.getByRole("button", { name: "下一页" }).isDisabled(), true);
});

test("Library filters by health across the whole source and resumes only a missing index once", async t => {
  const requests = [];
  const queries = [];
  const page = await openConsole(t, "library", {
    "/api/items": (_, url) => {
      const query = Object.fromEntries(url.searchParams);
      queries.push(query);
      const failed = { ...item, title: "Index error", health_status: "error", health_label: "Index failed",
        health_reason: "ES offline", can_resume: true };
      return { ...library, counts: { all: 100, ok: 96, error: 2, warn: 2 },
        items: [query.health === "error" ? failed : item] };
    },
    "/api/items/sample/resume": req => {
      requests.push(req.postDataJSON());
      return { job_id: "retry-job", status: "queued" };
    },
  });
  await page.getByLabel("作者", { exact: true }).selectOption("Alex");
  await page.getByRole("button", { name: /失败\s*2/ }).click();
  await page.getByText("Index error", { exact: true }).waitFor();
  assert.equal(queries.at(-1).creator, "Alex");
  assert.equal(queries.at(-1).health, "error");
  const resume = page.getByRole("button", { name: "继续" });
  assert.equal(await resume.evaluate(el => getComputedStyle(el).opacity), "1");
  await resume.click();
  await page.locator('a[href="#add"]').waitFor();
  assert.equal(await page.locator(".row-actions .secondary").isDisabled(), true);
  assert.deepEqual(requests, [{ extract: false, normalize: false, classify_series: false, index: true }]);
  const filtered = page.waitForResponse(response => response.url().includes("source=pdf_document"));
  await page.getByLabel("来源", { exact: true }).selectOption("pdf_document");
  await filtered;
  assert.equal(queries.at(-1).source, "pdf_document");
  assert.ok(!queries.at(-1).creator);
});
