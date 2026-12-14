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
