/** A text-only long-video board (t2va-long) created from the canvas menu with a seed, generated and
 * edited hop by hop through the real H3 long-video adapter. Start creation_server.py with
 * --http-generation-fixture; a loopback HTTP service stands in for the text-only long-video service. */
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { spawnSync } from "node:child_process";
import { launchBrowser } from "./engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
async function call(path, body) {
  const response = await fetch(api + path, { headers, ...(body ? { method: "POST", body: JSON.stringify(body) } : {}) });
  assert.ok(response.ok, await response.clone().text());
  return response.json();
}
async function until(read, accepts, label, timeout = 30000) {
  const deadline = Date.now() + timeout;
  let value;
  while (Date.now() < deadline) {
    value = await read();
    if (accepts(value)) return value;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw Error(`${label}: ${JSON.stringify(value)?.slice(0, 2000)}`);
}
assert.equal((await call("/api/creation-test-health")).httpGenerationFixture, true);

let clips = 0;
function clip() {
  const made = spawnSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "color=c=green:s=36x64:r=24", "-t", "1",
    "-metadata", `title=t2va-${++clips}`, "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
    "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"]);
  assert.equal(made.status, 0, made.stderr.toString());
  return made.stdout;
}

const jobs = new Map(), calls = [];
function advance(job) {
  if (job.status !== "queued" && job.status !== "running") return;
  job.status = "running";
  const revision = String(job.revision);
  const edit = job.rerolls.find((item) => String(item.revision) === revision && item.mode === "regen");
  const slot = job.hops.find((value) => value.status === "queued");
  if (slot) {
    slot.tries.push({ r: slot.tries.length, rev: job.revision });
    slot.r = slot.tries.length - 1;
    if (!edit) slot.done[revision] = slot.r;
    slot.status = "completed";
    return;
  }
  for (const value of job.hops) value.done[revision] ??= value.r;
  const locked = edit && edit.hop + 1 < job.hops.length;
  job.revisions[revision] = {
    mode: edit ? "regen" : "chain",
    tries: job.hops.map((value) => value.r),
    seams: job.hops.slice(1).map((_, index) => {
      const hop = index + 1, review = locked && hop === edit.hop + 1;
      return { hop, status: review ? "review" : "match", overlap_ok: true, video_identical: true, audio_xcorr: 0.995,
        audio_lag_samples: 0, entry: review ? { flag: "review", W: 4.2, entry: 3.1, step_db: 1.5, lf_db: 2 } : null };
    }),
    tail_lock: locked ? { hop: edit.hop, frames: [260, 277], identical: true } : null,
  };
  job.status = "completed";
  job.final = `final_v${revision}.mp4`;
}
const service = createServer(async (request, response) => {
  try {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const body = Buffer.concat(chunks);
    const url = new URL(request.url, "http://fixture");
    const send = (status, value) =>
      response.writeHead(status, { "Content-Type": "application/json" }).end(JSON.stringify(value));
    if (request.method === "POST" && url.pathname === "/api/jobs") {
      const form = await new Request("http://fixture/api/jobs", { method: "POST", headers: request.headers, body }).formData();
      const fields = Object.fromEntries([...form.entries()].filter(([, value]) => typeof value === "string"));
      const files = [...form.entries()].filter(([, value]) => typeof value !== "string").length;
      const board = JSON.parse(fields.storyboard);
      calls.push({ method: "POST", path: url.pathname, contentType: request.headers["content-type"], fields, files, board });
      jobs.set(fields.id, { id: fields.id, status: "queued", revision: 1, rerolls: [], revisions: {}, final: null,
        hops: board.segments.map((_, i) => ({ i, status: "queued", r: null, tries: [], done: {} })) });
      return send(202, { id: fields.id, job: {}, queue_position: 0 });
    }
    const match = /^\/api\/jobs\/([^/]+)(\/.*)?$/.exec(url.pathname);
    const job = match && jobs.get(match[1]);
    if (!job) return send(404, { error: { message: "no such job" } });
    const rest = match[2] ?? "";
    if (request.method === "GET" && !rest) {
      advance(job);
      return send(200, job);
    }
    if (request.method === "POST" && (rest === "/reroll" || rest === "/regen")) {
      const value = JSON.parse(body.toString());
      calls.push({ method: "POST", path: rest, body: value });
      let prior = job.rerolls.find((item) => item.key === value.key);
      if (!prior) {
        job.revision += 1;
        job.status = "queued";
        for (const slot of rest === "/regen" ? [job.hops[value.hop]] : job.hops.slice(value.hop)) slot.status = "queued";
        prior = { key: value.key, revision: job.revision, hop: value.hop,
          until: rest === "/regen" ? value.hop : job.hops.length - 1, ...(rest === "/regen" ? { mode: "regen" } : {}) };
        job.rerolls.push(prior);
      }
      return send(rest === "/regen" ? 202 : 200,
        { id: job.id, revision: prior.revision, from_hop: prior.hop, to_hop: prior.until });
    }
    if (request.method === "GET" && (/^\/hops\/\d+\/preview$/.test(rest) || /^\/file\/final_v\d+\.mp4$/.test(rest))) {
      calls.push({ method: "GET", path: rest, r: url.searchParams.get("r") });
      return response.writeHead(200, { "Content-Type": "video/mp4" }).end(clip());
    }
    if (request.method === "POST" && rest === "/cancel") return send(200, { id: job.id });
    // A text-only service is never asked to add images to a job.
    throw Error(`Unexpected long-video request: ${request.method} ${url.pathname}`);
  } catch (error) {
    response.writeHead(500).end(String(error));
  }
});
service.listen(0, "127.0.0.1");
await once(service, "listening");

const browser = await launchBrowser();
try {
  const origin = `http://127.0.0.1:${service.address().port}`;
  const model = (modelId) => call("/api/model-configs", {
    kind: "video", url: origin, modelId, apiKey: "", protocol: "h3_long_video", connectionType: "self_hosted",
    authMode: "none", capabilityAutoCheck: false,
  });
  const ref2va = await model("ref2va-long");
  const t2va = await model("t2va-long");
  assert.equal(t2va.inputRules.profile, "h3-long-video-t2va");
  const projectId = crypto.randomUUID(), path = `/api/creation/projects/${projectId}`;
  await call(path + "/commands", { projectId, commandId: crypto.randomUUID(), type: "project.create",
    payload: { name: `Text-only long video ${projectId.slice(0, 8)}` } });
  const page = await browser.newPage({ locale: "en-US", viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(20000);
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    localStorage.setItem("opendirector.locale.v1", "en-US");
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
  });
  await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
  await page.getByText("Saved on this device", { exact: true }).waitFor();

  await page.locator(".react-flow__pane").dblclick({ position: { x: 520, y: 360 } });
  await page.getByRole("menuitem", { name: "New long-video board", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New long-video board", exact: true });
  const videoModel = dialog.getByLabel("Video model", { exact: true });
  // With a full-reference service set up, the dialog opens on that workflow.
  await dialog.getByRole("radio", { name: /^Full reference/ }).waitFor();
  assert.equal(await dialog.getByRole("radio", { name: /^Full reference/ }).isChecked(), true);
  await videoModel.selectOption(ref2va.id);
  await dialog.getByLabel("Image model", { exact: true }).waitFor();
  await dialog.getByLabel("Row 1 image prompt", { exact: true }).waitFor();
  await dialog.getByRole("radio", { name: /^Text only/ }).check();
  await videoModel.selectOption(t2va.id);
  assert.ok((await videoModel.locator("option").allTextContents()).length >= 1);
  assert.equal(await videoModel.locator(`option[value="${ref2va.id}"]`).count(), 0);
  for (const label of ["Image model", "Row 1 image prompt", "Character sheet prompt (optional)"])
    assert.equal(await dialog.getByLabel(label, { exact: true }).count(), 0, label);
  assert.deepEqual(await dialog.getByLabel("Aspect ratio", { exact: true }).locator("option").allTextContents(),
    ["16:9", "9:16", "1:1"]);
  await dialog.getByLabel("Aspect ratio", { exact: true }).selectOption("9:16");
  await dialog.getByLabel("Title", { exact: true }).fill("Night market");
  const prompts = [
    "integrated_multimodal_description: [Shot 1] A Shiba Inu cook opens the noodle stall at dusk.",
    "integrated_multimodal_description: [Shot 1] The stall continues: the cook serves a bowl of noodles.",
    "integrated_multimodal_description: [Shot 1] The stall continues: the cook takes the lantern down.",
  ];
  for (const [index, prompt] of prompts.entries()) {
    if (index) await dialog.getByRole("button", { name: "Add a row", exact: true }).click();
    await dialog.getByLabel(`Row ${index + 1} video prompt`, { exact: true }).fill(prompt);
  }
  await dialog.getByText("Total 32.8 s · Up to 28 rows", { exact: true }).waitFor();
  const seedField = dialog.getByLabel("Seed (optional)", { exact: true });
  await seedField.fill("12.5");
  await dialog.getByText("The seed must be a whole number from 0 to 1073741823.", { exact: true }).waitFor();
  assert.equal(await dialog.getByRole("button", { name: "Create", exact: true }).isDisabled(), true);
  await seedField.fill("11602951");
  await dialog.getByRole("button", { name: "Create", exact: true }).click();
  await dialog.waitFor({ state: "detached" });

  const laidOut = await until(() => call(path), (snapshot) => snapshot.canvasItems.some((item) => item.longVideo?.role === "board"),
    "text-only board created from the dialog");
  const boardItem = laidOut.canvasItems.find((item) => item.longVideo?.role === "board");
  const finalItem = laidOut.canvasItems.find((item) => item.parentId === boardItem.id && item.kind === "video");
  const finalSpec = laidOut.generationSpecs.find((spec) => spec.id === finalItem.binding.objectRef.id);
  assert.equal(finalSpec.modelConfigId, t2va.id);
  assert.equal(finalSpec.parameters.seed, 11602951);
  assert.equal(finalSpec.parameters.aspectRatio, "9:16");
  const rows = laidOut.canvasItems.filter((item) => item.longVideo?.role === "row").sort((a, b) => a.longVideo.hop - b.longVideo.hop);
  assert.deepEqual(rows.map((row) => laidOut.canvasItems.filter((item) => item.parentId === row.id).map((item) => item.kind)),
    [["video"], ["video"], ["video"]]);
  const hopIds = rows.map((row) => laidOut.canvasItems.find((item) => item.parentId === row.id).id);
  assert.deepEqual(hopIds.map((id) => {
    const item = laidOut.canvasItems.find((value) => value.id === id);
    return laidOut.generationSpecs.find((spec) => spec.id === item.binding.objectRef.id).prompt;
  }), prompts);
  assert.equal(laidOut.references.length, 0);
  assert.equal(laidOut.assets.length, 0);

  const settledRun = async (count, label) => until(() => call(path), (snapshot) => {
    const leads = snapshot.jobs.filter((job) => job.adapterParameters?.board);
    return leads.length === count && snapshot.jobs.every((job) => job.status === "succeeded");
  }, label);
  const accepted = await page.evaluate(async ({ projectId, finalId }) => {
    const { creationClient } = await import("/src/backend/creationClient.ts");
    return (await creationClient(projectId).submit(finalId)).status;
  }, { projectId, finalId: finalItem.id });
  assert.equal(accepted, "accepted");
  await settledRun(1, "whole text-only board");
  const created = calls.find((item) => item.path === "/api/jobs");
  assert.equal(created.files, 0);
  assert.match(created.contentType, /^application\/x-www-form-urlencoded/);
  assert.equal(created.fields.seed, "11602951");
  assert.equal(created.fields.aspect_ratio, "9:16");
  assert.deepEqual(created.board.segments.map((segment) => Object.keys(segment).sort()), Array(3).fill(["duration", "prompt"]));
  assert.deepEqual(created.board.segments.map((segment) => segment.prompt), prompts);

  const select = async (id) => {
    const close = page.getByRole("button", { name: "Close generation panel", exact: true });
    if (await close.count()) await close.click();
    await page.locator(".cw-workspace").focus();
    await page.keyboard.press("Shift+1");
    await page.locator(`.react-flow__node[data-id="${id}"] .cw-node-heading`).first().click();
  };
  const onward = page.getByRole("button", { name: "Regenerate from this hop onward", exact: true });
  const hopOnly = page.getByRole("button", { name: "Regenerate this hop only", exact: true });
  const settings = page.getByRole("button", { name: "Generation settings", exact: true });
  const seedInput = page.getByLabel("Seed", { exact: true });
  await select(hopIds[0]);
  await onward.waitFor();
  assert.equal(await hopOnly.count(), 0);
  await page.getByText("Fixed hop length: 11.542 s, then 10.625 s each", { exact: true }).waitFor();

  await select(hopIds[1]);
  await hopOnly.waitFor();
  await settings.click();
  await page.getByRole("dialog", { name: "Generation settings", exact: true }).waitFor();
  // A row keeps or replaces its hop's seed when it runs; it fixes none of its own.
  assert.equal(await seedInput.count(), 0);
  await page.keyboard.press("Escape");
  await until(() => hopOnly.isEnabled(), Boolean, "hop-only button enabled");
  await hopOnly.click();
  await settledRun(2, "hop-only run");
  const seam = page.locator(`.react-flow__node[data-id="${hopIds[1]}"] .cw-seam-pill`);
  await until(() => seam.getAttribute("title"),
    (title) => title === "Revision 2 · head seam: frames match · tail seam: check the lock-in point", "row seam badge after one hop");

  await until(() => hopOnly.isEnabled(), Boolean, "hop-only button before onward");
  await page.getByRole("button", { name: "Choose what to regenerate", exact: true }).click();
  const options = page.getByRole("dialog", { name: "Choose what to regenerate", exact: true });
  await options.getByText("Keep the seed", { exact: true }).waitFor();
  await options.getByRole("button", { name: /^Regenerate from this hop onward/ }).click();
  await settledRun(3, "onward run");
  const edits = calls.filter((item) => item.path === "/regen" || item.path === "/reroll");
  assert.deepEqual(edits.map((item) => [item.path, item.body.hop]), [["/regen", 1], ["/reroll", 1]]);
  assert.deepEqual(Object.keys(edits[0].body).sort(), ["hop", "key", "prompt", "seed"]);
  assert.deepEqual(Object.keys(edits[1].body).sort(), ["hop", "key", "prompts"]);
  assert.deepEqual(Object.keys(edits[1].body.prompts), ["1", "2"]);
  assert.equal(calls.filter((item) => item.path === "/images").length, 0);

  await select(finalItem.id);
  await settings.waitFor();
  // A text-only service has a single input layout, so the composer offers no mode to choose.
  assert.equal(await page.getByRole("combobox", { name: "Video mode", exact: true }).count(), 0);
  await settings.click();
  await until(() => seedInput.inputValue(), (value) => value === "11602951", "final node seed");
  await seedInput.fill("");
  const cleared = await until(() => call(path), (snapshot) =>
    snapshot.generationSpecs.find((spec) => spec.id === finalSpec.id).parameters.seed === undefined, "seed cleared");
  assert.equal(cleared.generationSpecs.find((spec) => spec.id === finalSpec.id).parameters.aspectRatio, "9:16");
  await seedInput.fill("42");
  await until(() => call(path), (snapshot) =>
    snapshot.generationSpecs.find((spec) => spec.id === finalSpec.id).parameters.seed === 42, "seed changed");
  await page.keyboard.press("Escape");
  await page.close();

  const zh = await browser.newPage({ locale: "zh-CN", viewport: { width: 1440, height: 900 } });
  zh.setDefaultTimeout(20000);
  zh.on("pageerror", (error) => errors.push(error.message));
  await zh.addInitScript(() => {
    localStorage.setItem("opendirector.locale.v1", "zh-CN");
    localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
  });
  await zh.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
  const take = zh.getByRole("button", { name: "在此编辑", exact: true });
  await Promise.race([take.waitFor(), zh.getByText("已保存到本机", { exact: true }).waitFor()]);
  if (await take.count()) await take.click();
  await zh.getByText("已保存到本机", { exact: true }).waitFor();
  const empty = await zh.evaluate(() => {
    const pane = document.querySelector(".react-flow__pane").getBoundingClientRect();
    for (let y = pane.bottom - 120; y > pane.top + 120; y -= 40)
      for (let x = pane.left + 160; x < pane.right - 80; x += 40)
        if (document.elementFromPoint(x, y)?.classList.contains("react-flow__pane")) return { x, y };
    return null;
  });
  assert.ok(empty, "an empty point on the canvas");
  await zh.mouse.dblclick(empty.x, empty.y);
  await zh.getByRole("menuitem", { name: "新建长视频分镜板", exact: true }).click();
  const zhDialog = zh.getByRole("dialog", { name: "新建长视频分镜板", exact: true });
  await zhDialog.getByText("工作流", { exact: true }).waitFor();
  await zhDialog.getByText("每行配 H3-Image 分镜图，成片可参考视频和音频。需要 H3-Image 服务和 ref2va 长视频服务。", { exact: true }).waitFor();
  await zhDialog.getByRole("radio", { name: /^纯文本/ }).check();
  await zhDialog.getByText("每行只写视频提示词，不用图片和参考素材。需要 t2va 长视频服务。", { exact: true }).waitFor();
  await zhDialog.getByLabel("随机种子（可选）", { exact: true }).waitFor();
  assert.equal(await zhDialog.getByLabel("图像模型", { exact: true }).count(), 0);
  await zhDialog.getByRole("button", { name: "取消", exact: true }).click();
  await zhDialog.waitFor({ state: "detached" });
  await zh.close();
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ projectId, edits: edits.map((item) => item.path), seed: created.fields.seed }));
} finally {
  await browser.close();
  service.close();
}
