import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";
import { test } from "node:test";
import { openConsole } from "./browser.mjs";

const collection = "https://space.bilibili.com/123/lists/456";
const timestamp = "2026-12-14T08:00:00+08:00";

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function job(jobId, status, fields = {}) {
  return {
    job_id: jobId, status, targets: [collection], current_target_index: 1, current_target: collection,
    options: { normalize: true, classify_series: true, index: true },
    steps: [], results: [], errors: [], logs: [], created_at: timestamp, updated_at: timestamp,
    ...fields,
  };
}

test("an active collection shows item progress and its current step above Add sources", async t => {
  const rows = [
    { item_id: "done", title: "Completed note", status: "downloaded" },
    { item_id: "failed", title: "Failed note", status: "downloaded" },
    { item_id: "active", title: "Active note", status: "downloaded" },
    { item_id: "waiting", title: "Waiting note", status: "skipped", reason: "already_ingested" },
    { source_url: "https://www.bilibili.com/video/unavailable", status: "failed", error: "Download rejected" },
  ];
  const steps = [
    { name: "add", status: "failed", result: rows },
    { name: "extract", item_id: "done", status: "succeeded" },
    { name: "extract", item_id: "failed", status: "failed", error: "Transcript unavailable" },
    { name: "extract", item_id: "active", status: "succeeded" },
    { name: "normalize", item_id: "done", status: "succeeded" },
    { name: "normalize", item_id: "active", status: "running" },
  ];
  const running = job("active-job", "running", { options: { classify_series: false, index: false }, steps });
  const page = await openConsole(t, "add", { "/api/add-jobs": { jobs: [job("older-job", "succeeded"), running] } });
  const pipeline = page.getByRole("region", { name: "Pipeline Status" });
  const first = pipeline.locator("article").first();
  await first.getByText("Running", { exact: true }).waitFor();
  const sourcePosition = await page.getByText("Add Source", { exact: true }).boundingBox();
  const pipelinePosition = await pipeline.boundingBox();
  assert.ok(pipelinePosition.y < sourcePosition.y);
  await first.getByText("1 completed", { exact: true }).waitFor();
  await first.getByText("2 failed", { exact: true }).waitFor();
  await first.getByText("2 remaining", { exact: true }).waitFor();
  const progress = first.getByRole("progressbar", { name: "Item progress" });
  assert.equal(await progress.getAttribute("max"), "5");
  assert.equal(await progress.getAttribute("value"), "3");
  await first.getByText("Normalize · Active note", { exact: true }).waitFor();
});

test("a running job can be canceled once while the current step finishes", async t => {
  const running = job("active", "running");
  let cancels = 0;
  const page = await openConsole(t, "add", {
    "/api/add-jobs": () => ({ jobs: [{ ...running, cancel_requested: !!cancels }] }),
    "/api/add-jobs/active/cancel": req => {
      assert.equal(req.method(), "POST");
      cancels++;
      return { ...running, cancel_requested: true };
    },
  });
  const pipeline = page.getByRole("region", { name: "Pipeline Status" });
  await pipeline.getByText("Running", { exact: true }).waitFor();
  const cancel = pipeline.getByRole("button", { name: "Cancel" });
  assert.equal(await cancel.count(), 1);
  await cancel.click();
  const pending = pipeline.getByRole("button", { name: "Canceling…" });
  await pending.waitFor();
  assert.equal(await pending.isDisabled(), true);
  assert.equal(cancels, 1);
});

test("Resume submits only the selected failed item and displays the returned job", async t => {
  const failed = job("failed-collection", "completed_with_errors", { steps: [
    { name: "add", status: "failed", result: [
      { item_id: "retry-me", title: "Persisted note", status: "downloaded" },
      { source_url: "https://www.bilibili.com/video/not-saved", status: "failed", error: "Source not saved" },
    ] },
    { name: "extract", item_id: "retry-me", status: "failed", error: "Extract failed" },
  ] });
  const requests = [];
  const page = await openConsole(t, "add", {
    "/api/add-jobs": req => {
      assert.equal(req.method(), "GET");
      return { jobs: [failed] };
    },
    "/api/items/retry-me/resume": req => {
      requests.push(req.method());
      return job("resumed-job", "queued", { mode: "resume_item", targets: ["retry-me"], current_target: "" });
    },
  });
  const pipeline = page.getByRole("region", { name: "Pipeline Status" });
  const resume = pipeline.getByRole("button", { name: "Resume item" });
  await resume.waitFor();
  assert.equal(await resume.count(), 1);
  assert.deepEqual(requests, []);
  assert.equal(await pipeline.getByRole("link", { name: "Library" }).getAttribute("href"), "#library");
  await resume.click();
  await pipeline.locator("article").first().getByText("Queued", { exact: true }).waitFor();
  assert.deepEqual(requests, ["POST"]);
  assert.equal(await resume.isDisabled(), true);
});

test("a saved failed download can resume from Add without replaying its collection", async t => {
  const failed = job("download", "completed_with_errors", { steps: [
    { name: "add", status: "failed", result: [
      { item_id: "part2", status: "failed", error: "Interrupted download" },
      { status: "failed", error: "No record" },
    ] },
  ] });
  const requests = [];
  const page = await openConsole(t, "add", {
    "/api/add-jobs": { jobs: [failed] },
    "/api/items/part2/resume": req => {
      requests.push(req.postDataJSON());
      return job("retry", "queued", { mode: "resume_item", targets: ["part2"], current_target: "" });
    },
  });
  await page.getByText("Interrupted download", { exact: true }).waitFor();
  const retry = page.getByRole("button", { name: "Resume item" });
  assert.equal(await retry.count(), 1);
  await retry.click();
  await page.getByText("Queued", { exact: true }).first().waitFor();
  assert.deepEqual(requests, [{ extract: true, normalize: true, classify_series: true, index: true }]);
});

test("Add job polling stays single-flight and stops once the jobs finish", async t => {
  const active = job("running-job", "running");
  const finished = job("running-job", "succeeded");
  let reads = 0;
  let itemReads = 0;
  const poll = deferred();
  const page = await openConsole(t, "add", {
    "/api/add-jobs": async req => {
      assert.equal(req.method(), "GET");
      reads++;
      if (reads === 1) return { jobs: [active] };
      if (reads === 2) await poll.promise;
      return { jobs: [finished] };
    },
    "/api/items": () => {
      itemReads++;
      return { items: [] };
    },
  });
  const status = page.getByRole("region", { name: "Pipeline Status" });
  await status.getByText("Running", { exact: true }).waitFor();
  const initialItemReads = itemReads;
  const refresh = status.getByRole("button", { name: "Refresh" });
  await refresh.click();
  try {
    await delay(2200);
    assert.equal(reads, 2);
    assert.equal(await refresh.isDisabled(), true);
  } finally {
    poll.resolve();
  }
  await status.getByText("Succeeded", { exact: true }).waitFor();
  await delay(2200);
  assert.equal(reads, 2);
  assert.equal(itemReads, initialItemReads);
  await Promise.all([
    page.waitForResponse(response => response.url().endsWith("/api/add-jobs")),
    refresh.click(),
  ]);
  assert.equal(reads, 3);
});

test("a list request in flight keeps its other jobs and the newly returned job", async t => {
  const listStarted = deferred();
  const listRelease = deferred();
  const newTarget = "https://www.bilibili.com/video/new";
  const page = await openConsole(t, "add", {
    "/api/add-jobs": async req => {
      if (req.method() === "POST") {
        assert.deepEqual(req.postDataJSON().targets, [newTarget]);
        return job("new-job", "succeeded", { targets: [newTarget], current_target: newTarget });
      }
      listStarted.resolve();
      await listRelease.promise;
      return { jobs: [job("old-job", "succeeded")] };
    },
  });
  const pipeline = page.getByRole("region", { name: "Pipeline Status" });
  await listStarted.promise;
  try {
    await page.locator(".add-box").first().fill(newTarget);
    await page.locator(".add-panel").getByRole("button", { name: "Add", exact: true }).click();
    await pipeline.getByText(newTarget, { exact: true }).waitFor();
  } finally {
    listRelease.resolve();
  }
  await pipeline.getByText(collection, { exact: true }).waitFor();
  assert.equal(await pipeline.getByText(newTarget, { exact: true }).isVisible(), true);
});

test("Retry starts at the failed stage and respects the job's disabled stages", async t => {
  const failed = job("failed-normalize", "completed_with_errors", {
    options: { extract: true, normalize: true, classify_series: false, index: true },
    steps: [{ name: "normalize", item_id: "one", status: "failed", error: "Interrupted" }],
  });
  const requests = [];
  const page = await openConsole(t, "add", {
    "/api/add-jobs": { jobs: [failed] },
    "/api/items/one/resume": req => {
      requests.push(req.postDataJSON());
      return job("retry-normalize", "queued", { mode: "resume_item", targets: ["one"] });
    },
  });
  await page.getByRole("button", { name: "Resume item" }).click();
  await page.getByText("Queued", { exact: true }).first().waitFor();
  assert.deepEqual(requests, [{ extract: false, normalize: true, classify_series: false, index: true }]);
});

test("consecutive Tencent meetings submit independent titles, speakers and organizations", async t => {
  const targets = [1, 2].map(n => `curl 'https://meeting.tencent.com/TM-20261214120000-1-recording-${n}.mp4'`);
  const posted = [];
  const page = await openConsole(t, "add", {
    "/api/add-jobs": req => {
      if (req.method() === "GET") return { jobs: [] };
      posted.push(req.postDataJSON());
      return job("meetings", "succeeded", { targets });
    },
  });
  await page.getByRole("combobox", { name: "Inputs" }).selectOption("2");
  for (const [i, target] of targets.entries()) await page.locator(".add-box").nth(i).fill(target);
  await page.locator(".add-panel").getByRole("button", { name: "Add", exact: true }).click();
  const dialog = page.locator(".modal-card");
  const title = dialog.getByLabel("标题标记");
  const speaker = dialog.getByLabel("作者 / 主讲人");
  const organization = dialog.getByLabel("组织");
  const next = dialog.getByRole("button", { name: "继续导入" });
  await dialog.getByText(/recording-1\.mp4/).waitFor();
  await title.fill("Meeting A");
  await speaker.fill("Alex");
  await organization.fill("Team A");
  await next.click();
  await dialog.getByText(/recording-2\.mp4/).waitFor();
  const secondDefaults = await Promise.all([title.inputValue(), speaker.inputValue(), organization.inputValue()]);
  await title.fill("Meeting B");
  await next.click();
  await page.getByText("Succeeded", { exact: true }).first().waitFor();
  assert.equal(posted.length, 1);
  assert.deepEqual(posted[0].targets, targets);
  assert.deepEqual(posted[0].metadata_by_target, {
    [targets[0]]: { display_title: "Meeting A", author_name: "Alex", organization_name: "Team A" },
    [targets[1]]: { display_title: "Meeting B", author_name: "", organization_name: "" },
  });
  assert.deepEqual(secondDefaults, ["", "", ""]);
});

test("Add avoids offering insights when a previous server would ignore the mode", async t => {
  const page = await openConsole(t, "add", {
    "/api/add-jobs": { jobs: [job("legacy", "succeeded")] }
  });
  await page.getByText("Succeeded", { exact: true }).first().waitFor();
  assert.equal(await page.getByRole("option", { name: "观点与经验" }).count(), 0);
});

test("Add defaults to research and sends the chosen mode with a collection", async t => {
  const posted = [];
  const page = await openConsole(t, "add", {
    "/api/add-jobs": req => {
      if (req.method() === "GET") return { jobs: [], normalize_modes: ["research", "insights"] };
      posted.push(req.postDataJSON());
      return job("insights-job", "succeeded");
    }
  });
  const mode = page.getByRole("combobox", { name: "Normalize" });
  assert.equal(await mode.inputValue(), "research");
  await mode.selectOption({ label: "观点与经验" });
  await page.locator(".add-box").first().fill(collection);
  await page.locator(".add-panel").getByRole("button", { name: "Add", exact: true }).click();
  await page.getByText("Succeeded", { exact: true }).first().waitFor();
  assert.equal(posted[0].normalize_mode, "insights");
  assert.deepEqual(posted[0].targets, [collection]);
});
