import assert from "node:assert/strict";
import { test } from "node:test";
import { openConsole } from "./browser.mjs";

const preset = { preset_id: "up", label: "关注的讲师", target: "https://space.bilibili.com/123" };
const videos = [1, 2].map(n => ({ id: "BV" + n, title: "公开课 " + n, published_at: "2026-01-01T03:00:00+00:00",
  url: "https://www.bilibili.com/video/BV" + n }));
const off = { preset_id: "up", enabled: false, initialized: false, checking: false, pending: [], error: "" };
const active = { ...off, enabled: true, initialized: true, pending: videos };
const presets = { presets: [preset, { preset_id: "other", label: "其他预设", target: "https://example.org" }] };

test("Bilibili updates are opt-in, polling baseline never runs Add, failures permit recheck", async t => {
  const calls = [];
  let sub = off;
  const page = await openConsole(t, "add", {
    "/api/add-presets": presets,
    "/api/subscriptions": () => ({ subscriptions: [sub] }),
    "/api/subscriptions/up": req => {
      calls.push([req.method(), req.postDataJSON()]);
      if (!req.postDataJSON().enabled) return sub = off;
      sub = { ...off, enabled: true, error: "列表暂不可用" };
      return { ...off, enabled: true, checking: true };
    },
    "/api/subscriptions/up/check": req => {
      calls.push([req.method(), "check"]);
      return sub = { ...active, pending: [] };
    },
    "/api/add-jobs": req => { assert.equal(req.method(), "GET"); return { jobs: [] }; },
  });
  const panel = page.getByRole("region", { name: "Bilibili 更新" });
  await panel.getByText(preset.label, { exact: true }).waitFor();
  assert.equal(await panel.getByText("其他预设").count(), 0);
  assert.equal(calls.length, 0);
  await panel.getByRole("button", { name: "订阅更新" }).click();
  await panel.getByText("列表暂不可用").waitFor({ timeout: 6000 });
  await panel.getByRole("button", { name: "立即检查" }).click();
  await panel.getByText("暂无更新").waitFor();
  await panel.getByRole("button", { name: "暂停订阅" }).click();
  await panel.getByRole("button", { name: "订阅更新" }).waitFor();
  assert.deepEqual(calls, [["PUT", {enabled:true}], ["POST", "check"], ["PUT", {enabled:false}]]);
});

test("only confirmed individual videos go to Add with the selected Normalize mode", async t => {
  let sub = active;
  const posts = [];
  const jobs = [];
  const page = await openConsole(t, "add", {
    "/api/add-presets": presets,
    "/api/subscriptions": () => ({ subscriptions: [sub] }),
    "/api/add-jobs": req => {
      if (req.method() === "GET") return { jobs, normalize_modes: ["research", "insights"] };
      posts.push(req.postDataJSON());
      const job = { job_id: "added", status: "queued", targets: posts[0].targets, steps: [], results: [],
        logs: [], errors: [], created_at:"2026-01-01", updated_at:"2026-01-01", current_target_index:0 };
      jobs.push(job);
      return job;
    },
    "/api/subscriptions/up/dismiss": req => {
      assert.deepEqual(req.postDataJSON(), { ids: [videos[1].id] });
      return sub = { ...active, pending: videos.slice(0, 1) };
    },
  });
  const panel = page.getByRole("region", { name: "Bilibili 更新" });
  await page.getByLabel("Normalize").selectOption("insights");
  const first = panel.getByRole("checkbox", { name: "公开课 1" });
  await first.waitFor();
  assert.equal(await first.isChecked(), false);
  await first.check();
  await panel.getByRole("button", { name: /导入所选/ }).click();
  await page.getByRole("button", { name: "Cancel" }).click();
  assert.equal(posts.length, 0);
  await panel.getByRole("button", { name: /导入所选/ }).click();
  await page.getByRole("button", { name: "确认导入" }).click();
  await page.getByText("已在队列中", { exact: true }).waitFor();
  assert.deepEqual(posts.map(p => [p.targets, p.normalize_mode]), [[[videos[0].url], "insights"]]);
  assert.equal(await first.isDisabled(), true);
  await panel.getByRole("checkbox", { name: "公开课 2" }).check();
  await panel.getByRole("button", { name: "忽略所选" }).click();
  await page.getByRole("button", { name: "确认忽略" }).click();
  await panel.getByText("公开课 2").waitFor({ state:"detached" });
  assert.equal(posts.length, 1);
});
