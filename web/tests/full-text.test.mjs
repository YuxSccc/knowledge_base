import assert from "node:assert/strict";
import { test } from "node:test";
import { fixtures, item, openConsole } from "./browser.mjs";

const textBefore = "📊背景信息。".repeat(230) + "\n第 7 页，定位之前。\n";
const textAfter = "改善 (Delta) 扩大，定位之后。\n" + "后续原文内容。".repeat(1700);
const matchStart = Array.from(textBefore).length;
const sourceText = textBefore + "增长" + textAfter;
const searchHit = {
  ...item, title: "原文标题", scope: "source", start: matchStart,
  snippet: "……增长改善 (Delta) 扩大……", location: "第 7 页",
};

function readFixture(text, requests) {
  const points = Array.from(text);
  return (_, url) => {
    const scope = url.searchParams.get("scope");
    const start = Number(url.searchParams.get("start"));
    const limit = Number(url.searchParams.get("limit"));
    requests.push({ scope, start, limit });
    const end = Math.min(start + limit, points.length);
    return { ...item, scope, start, text: points.slice(start, end).join(""), total: points.length,
      next_start: end < points.length ? end : null };
  };
}

test("Search filters and pages through source hits, keeping results after reading a Unicode position", async t => {
  const searches = [];
  const reads = [];
  let releaseFirstSearch;
  const firstSearch = new Promise(resolve => { releaseFirstSearch = resolve; });
  const page = await openConsole(t, "library", {
    "/api/kb/search": async (_, url) => {
      const query = Object.fromEntries(url.searchParams);
      searches.push(query);
      await firstSearch;
      const { limit, offset } = query;
      const hit = { ...searchHit, title: Number(offset) ? "原文标题 第二页结果" : searchHit.title };
      return { hits: [hit], total: Number(limit) + 1, limit: Number(limit), offset: Number(offset) };
    },
    "/api/kb/read/sample": readFixture(sourceText, reads),
  });
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await page.getByLabel("搜索范围").selectOption("source");
  const keyword = page.getByRole("searchbox");
  await page.getByLabel("来源", { exact: true }).selectOption("pdf_document");
  await page.getByLabel("作者", { exact: true }).selectOption("Alex");
  await keyword.fill("增长 (Delta)");
  assert.equal(searches.length, 0);
  await keyword.press("Enter");
  await page.getByRole("status").getByText(/首次搜索需读取本地原文/).waitFor();
  releaseFirstSearch();
  await page.getByRole("link", { name: "原文标题", exact: true }).waitFor();

  assert.equal(searches.at(-1).scope, "source");
  assert.equal(searches.at(-1).q, "增长 (Delta)");
  assert.equal(searches.at(-1).creator, "Alex");
  assert.equal(searches.at(-1).creator_match, "exact");
  assert.equal(searches.at(-1).source, "pdf_document");
  assert.deepEqual(await page.locator("mark").allTextContents(), ["增长", "(Delta)"]);
  await page.getByText("Alex · PDF · 2026-12-01 · 第 7 页", { exact: true }).waitFor();
  await page.getByRole("button", { name: "下一页", exact: true }).click();

  const secondHit = page.getByRole("link", { name: "原文标题 第二页结果", exact: true });
  await secondHit.waitFor();
  assert.equal(searches.at(-1).offset, searches.at(-1).limit);
  assert.equal(await secondHit.getAttribute("href"), "#search?item=sample&scope=source&start=" + matchStart);
  await secondHit.click();

  const reading = page.getByRole("region", { name: "原文正文" });
  await reading.locator("mark").getByText("增长", { exact: true }).waitFor();
  await page.getByText(/定位之前。/).waitFor();
  await page.getByText(/定位之后。/).waitFor();
  assert.equal(reads[0].scope, "source");
  assert.ok(reads[0].start < matchStart);

  await page.getByRole("button", { name: "下一页", exact: true }).click();
  await reading.getByText(/后续原文内容。/).waitFor();
  assert.equal(await reading.locator("mark").count(), 0);
  assert.equal(reads[1].start, reads[0].start + reads[0].limit);

  await page.getByRole("button", { name: "上一页", exact: true }).click();
  await reading.locator("mark").getByText("增长", { exact: true }).waitFor();
  await page.getByRole("button", { name: "上一页", exact: true }).click();
  await reading.getByText(/📊背景信息。/).waitFor();
  assert.equal(reads[3].start, 0);
  assert.equal(reads[3].limit, reads[0].start);

  await page.getByRole("button", { name: /返回搜索结果/ }).click();
  await secondHit.waitFor();
  assert.equal(searches.length, 2);
  assert.equal(await keyword.inputValue(), "增长 (Delta)");
  assert.equal(await page.getByLabel("作者", { exact: true }).inputValue(), "Alex");
  assert.equal(await page.getByLabel("来源", { exact: true }).inputValue(), "pdf_document");
});

test("Library opens and reloads an external note citation with a Unicode offset", async t => {
  const itemId = "quote:item + %&";
  const reads = [];
  const page = await openConsole(t, "library?item=" + encodeURIComponent(itemId) + "&scope=note&start=5", {
    ["/api/kb/read/" + encodeURIComponent(itemId)]: readFixture("📊一二三四目标段落。", reads),
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("heading", { name: item.title }).waitFor();
  await page.locator("mark").getByText("目标段落。", { exact: true }).waitFor();

  await page.reload();
  await page.locator("mark").getByText("目标段落。", { exact: true }).waitFor();
  assert.deepEqual(reads.map(({ scope, start }) => ({ scope, start })), [
    { scope: "note", start: 0 }, { scope: "note", start: 0 },
  ]);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);

  await page.getByRole("button", { name: /返回 Library/ }).click();
  await page.getByRole("group", { name: "处理状态" }).waitFor();
  await page.getByRole("button", { name: item.title }).waitFor();
});

test("Library stays a document browser and can open unnormalized text, while Search defaults to notes", async t => {
  const searches = [];
  const reads = [];
  const page = await openConsole(t, "library", {
    "/api/items": fixtures["/api/items"],
    "/api/items/sample": { item, normalized: null },
    "/api/kb/search": (_, url) => {
      const query = Object.fromEntries(url.searchParams);
      searches.push(query);
      return {
        hits: [{ ...searchHit, scope: "note", title: "笔记标题", snippet: "Note body", location: "总结" }],
        total: 1, limit: Number(query.limit), offset: Number(query.offset),
      };
    },
    "/api/kb/read/sample": readFixture("没有 Normalize 的提取原文。", reads),
  });
  await page.getByRole("button", { name: item.title }).waitFor();
  assert.equal(await page.getByLabel("搜索范围").count(), 0);
  await page.getByRole("searchbox").fill("Library filter");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  assert.equal(await page.getByLabel("搜索范围").inputValue(), "note");
  assert.equal(await page.getByRole("searchbox").inputValue(), "");
  assert.equal(searches.length, 0);
  await page.getByRole("searchbox").fill("Note body");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  await page.getByRole("link", { name: "笔记标题", exact: true }).waitFor();
  assert.equal(searches.at(-1).scope, "note");

  await page.getByRole("button", { name: "Library", exact: true }).click();
  await page.getByRole("searchbox", { name: "搜索 Library" }).fill(item.title);
  await page.getByRole("button", { name: item.title }).click();
  await page.getByText("这个 item 还没有 normalized note。").waitFor();
  await page.getByRole("link", { name: "查看原文", exact: true }).click();
  await page.getByText("没有 Normalize 的提取原文。").waitFor();
  assert.equal(reads[0].scope, "source");
  assert.equal(reads[0].start, 0);
  await page.getByRole("button", { name: /返回详情/ }).click();
  await page.getByText("这个 item 还没有 normalized note。").waitFor();
  await page.getByRole("button", { name: /返回 Library/ }).click();
  assert.equal(await page.getByRole("searchbox").inputValue(), item.title);
});

test("Search can combine scopes, link to item details and fit a narrow screen", async t => {
  const calls = [];
  const page = await openConsole(t, "search", {
    "/api/items": (_, url) => {
      calls.push(url.searchParams.get("page_size"));
      return fixtures["/api/items"];
    },
    "/api/items/sample": { item, normalized: null },
    "/api/kb/search": (_, url) => {
      assert.equal(url.searchParams.get("scope"), "all");
      const hits = ["note", "source"].map(scope => ({
        ...searchHit, scope, start: 0, title: item.title, snippet: "共同主题",
      }));
      return { hits, total: 2, offset: 0, limit: 20 };
    },
    "/api/kb/read/sample": readFixture("共同主题和细节。", []),
  });
  await page.setViewportSize({ width: 360, height: 740 });
  await page.getByLabel("搜索范围").selectOption("all");
  await page.getByRole("searchbox").fill("共同主题");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  const hits = page.getByRole("listitem");
  await hits.nth(1).waitFor();
  assert.deepEqual(calls, ["1"]);
  await hits.first().getByText("笔记", { exact: true }).waitFor();
  await hits.nth(1).getByText("原文", { exact: true }).waitFor();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 360);
  await hits.nth(1).getByRole("link").click();
  await page.getByRole("region", { name: "原文正文" }).waitFor();
  await page.goBack();
  await hits.nth(1).waitFor();
  assert.equal(await page.getByRole("searchbox").inputValue(), "共同主题");
  await hits.first().getByRole("link").click();
  await page.getByRole("button", { name: "资料详情" }).click();
  await page.getByText("这个 item 还没有 normalized note。").waitFor();
  await page.getByRole("button", { name: /返回 Library/ }).click();
  await page.getByRole("button", { name: item.title }).waitFor();
});
