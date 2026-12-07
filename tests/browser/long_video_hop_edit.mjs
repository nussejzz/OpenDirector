/** Long-video board rows regenerate one hop or every later hop through the real
 * H3 long-video adapter. Start creation_server.py with --http-generation-fixture;
 * a loopback HTTP service stands in for the long-video service. */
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
  const made = spawnSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x36:r=24", "-t", "1",
    "-metadata", `title=clip-${++clips}`, "-c:v", "libx264", "-threads", "1", "-pix_fmt", "yuv420p",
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
      const id = form.get("id"), board = JSON.parse(form.get("storyboard"));
      calls.push({ method: "POST", path: url.pathname, id, segments: board.segments.length });
      jobs.set(id, { id, status: "queued", revision: 1, rerolls: [], revisions: {}, final: null,
        hops: board.segments.map((_, i) => ({ i, status: "queued", r: null, tries: [], done: {} })) });
      return send(202, { id, job: {}, queue_position: 0 });
    }
    const match = /^\/api\/jobs\/([^/]+)(\/.*)?$/.exec(url.pathname);
    const job = match && jobs.get(match[1]);
    if (!job) return send(404, { error: { message: "no such job" } });
    const rest = match[2] ?? "";
    if (request.method === "GET" && !rest) {
      advance(job);
      return send(200, job);
    }
    if (request.method === "POST" && rest === "/images") {
      const form = await new Request("http://fixture/images", { method: "POST", headers: request.headers, body }).formData();
      const count = form.getAll("images").length;
      calls.push({ method: "POST", path: rest, count });
      return send(200, { id: job.id, indices: Array.from({ length: count }, (_, index) => index) });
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
    throw Error(`Unexpected long-video request: ${request.method} ${url.pathname}`);
  } catch (error) {
    response.writeHead(500).end(String(error));
  }
});
service.listen(0, "127.0.0.1");
await once(service, "listening");

const browser = await launchBrowser();
try {
  const video = await call("/api/model-configs", {
    kind: "video", url: `http://127.0.0.1:${service.address().port}`, modelId: "ref2va-long", apiKey: "",
    protocol: "h3_long_video", connectionType: "self_hosted", authMode: "none", capabilityAutoCheck: false,
  });
  const projectId = crypto.randomUUID(), path = `/api/creation/projects/${projectId}`;
  await call(path + "/commands", { projectId, commandId: crypto.randomUUID(), type: "project.create",
    payload: { name: `Long-video hop edit ${projectId.slice(0, 8)}` } });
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
  await dialog.getByLabel("Title", { exact: true }).fill("Noodle stall");
  await dialog.getByLabel("Video model", { exact: true }).selectOption(video.id);
  const prompts = [
    "[Shot 1] <Picture 1> The stall opens and the cook lifts the lid.",
    "[Shot 1] <Picture 1> The camera moves in on the cook serving noodles.",
    "[Shot 1] <Picture 1> The cook takes the lantern down.",
  ];
  for (const [index, prompt] of prompts.entries()) {
    if (index) await dialog.getByRole("button", { name: "Add a row", exact: true }).click();
    await dialog.getByLabel(`Row ${index + 1} video prompt`, { exact: true }).fill(prompt);
  }
  await dialog.getByText("Total 32.8 s · Up to 28 rows", { exact: true }).waitFor();
  await dialog.getByRole("button", { name: "Create", exact: true }).click();
  await dialog.waitFor({ state: "detached" });
  const laidOut = await until(() => call(path), (snapshot) => snapshot.canvasItems.some((item) => item.longVideo?.role === "board"),
    "board created from the dialog");
  assert.deepEqual(laidOut.canvasItems.filter((item) => item.longVideo?.role === "row").map((item) => item.longVideo.hop).sort(),
    [0, 1, 2]);
  assert.deepEqual(laidOut.generationSpecs.filter((spec) => spec.kind === "video").map((spec) => spec.prompt).slice(1), prompts);

  const created = await page.evaluate(async ({ projectId }) => {
    const { creationClient, objectVersion } = await import("/src/backend/creationClient.ts");
    const client = creationClient(projectId);
    await client.refresh();
    const snapshot = client.snapshot;
    const board = snapshot.canvasItems.find((item) => item.longVideo?.role === "board");
    const final = snapshot.canvasItems.find((item) => item.parentId === board.id && item.kind === "video");
    const rows = snapshot.canvasItems.filter((item) => item.longVideo?.role === "row")
      .sort((a, b) => a.longVideo.hop - b.longVideo.hop);
    const hops = rows.map((row) => snapshot.canvasItems.find((item) => item.parentId === row.id && item.kind === "video"));
    for (const [index, hop] of hops.entries()) {
      const canvas = document.createElement("canvas");
      canvas.width = 64;
      canvas.height = 36;
      const context = canvas.getContext("2d");
      context.fillStyle = ["#c0392b", "#2980b9", "#27ae60"][index];
      context.fillRect(0, 0, 64, 36);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
      const asset = await client.importBlob(blob, `shot-${index + 1}.png`, "image");
      const imageId = crypto.randomUUID();
      const shown = await client.command("canvas.show", { item: {
        id: imageId, projectId, kind: "image", title: `Shot ${index + 1}`, parentId: hop.parentId,
        position: { x: 460, y: 56 }, binding: { role: "material", objectRef: asset },
      } });
      if (shown.status !== "applied") throw Error(JSON.stringify(shown));
      const current = client.snapshot;
      const item = current.canvasItems.find((value) => value.id === hop.id);
      const spec = current.generationSpecs.find((value) => value.id === item.binding.objectRef.id);
      const linked = await client.command("reference.add", { reference: {
        id: crypto.randomUUID(), projectId, targetSpecId: spec.id, binding: "follow_current",
        source: { objectType: "canvas_item", id: imageId },
      } }, [objectVersion("generation_spec", spec), objectVersion("canvas_item", item)]);
      if (linked.status !== "applied") throw Error(JSON.stringify(linked));
    }
    return { boardId: board.id, finalId: final.id, rowIds: rows.map((row) => row.id), hopIds: hops.map((hop) => hop.id) };
  }, { projectId });

  const settledRun = async (count, label) => until(() => call(path), (snapshot) => {
    const leads = snapshot.jobs.filter((job) => job.adapterParameters?.board);
    return leads.length === count && snapshot.jobs.every((job) => !["queued", "running"].includes(job.status)) &&
      snapshot.jobs.every((job) => job.status === "succeeded");
  }, label);
  const counts = async () => (await call(path + "/version-counts")).counts;

  const accepted = await page.evaluate(async ({ projectId, finalId }) => {
    const { creationClient } = await import("/src/backend/creationClient.ts");
    return (await creationClient(projectId).submit(finalId)).status;
  }, { projectId, finalId: created.finalId });
  assert.equal(accepted, "accepted");
  await settledRun(1, "whole board");
  assert.deepEqual(calls.filter((item) => item.method === "POST" && item.path === "/api/jobs").map((item) => item.segments), [3]);

  const select = async (id) => {
    const close = page.getByRole("button", { name: "Close generation panel", exact: true });
    if (await close.count()) await close.click();
    await page.locator(`.react-flow__node[data-id="${id}"] .cw-node-heading`).first().click();
  };
  await until(async () => (await counts())[created.hopIds[1]] ?? 0, (value) => value >= 1, "first row versions");
  await select(created.hopIds[0]);
  const onward = page.getByRole("button", { name: "Regenerate from this hop onward", exact: true });
  const hopOnly = page.getByRole("button", { name: "Regenerate this hop only", exact: true });
  await onward.waitFor();
  assert.equal(await hopOnly.count(), 0);

  await select(created.hopIds[1]);
  await hopOnly.waitFor();
  const before = await counts();
  await until(() => hopOnly.isEnabled(), Boolean, "hop-only button enabled");
  await hopOnly.click();
  await settledRun(2, "first hop-only run");
  await until(() => hopOnly.isEnabled(), Boolean, "hop-only button after first run");
  await page.locator(".cw-composer [contenteditable=true]").first().click();
  await page.keyboard.press("ControlOrMeta+Enter");
  await settledRun(3, "second hop-only run");
  const after = await until(counts, (value) => value[created.hopIds[1]] === before[created.hopIds[1]] + 2, "row versions");
  assert.equal(after[created.hopIds[0]], before[created.hopIds[0]]);
  assert.equal(after[created.hopIds[2]], before[created.hopIds[2]]);

  await until(() => hopOnly.isEnabled(), Boolean, "hop-only button before onward");
  await page.getByRole("button", { name: "Choose what to regenerate", exact: true }).click();
  const options = page.getByRole("dialog", { name: "Choose what to regenerate", exact: true });
  await options.getByRole("button", { name: /^Regenerate from this hop onward/ }).click();
  await settledRun(4, "onward run");
  const edits = calls.filter((item) => item.path === "/regen" || item.path === "/reroll");
  assert.deepEqual(edits.map((item) => [item.path, item.body.hop]), [["/regen", 1], ["/regen", 1], ["/reroll", 1]]);
  assert.deepEqual(edits.map((item) => item.body.seed ?? null), ["new", "new", null]);
  assert.deepEqual(Object.keys(edits[2].body.prompts), ["1", "2"]);

  await select(created.rowIds[1]);
  await page.locator(".cw-selection-toolbar").waitFor();
  for (const name of ["Run pipeline", "Rerun all"])
    assert.equal(await page.locator(".cw-selection-toolbar").getByRole("button", { name, exact: true }).count(), 0);
  const seam = page.locator(`.react-flow__node[data-id="${created.hopIds[1]}"] .cw-seam-pill`);
  await until(() => seam.getAttribute("title"), (title) => title === "Revision 4 · head seam: frames match · tail seam: frames match",
    "row seam badge after the onward run");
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
  const pick = async (id) => {
    const close = zh.getByRole("button", { name: "关闭生成面板", exact: true });
    if (await close.count()) await close.click();
    await zh.locator(`.react-flow__node[data-id="${id}"] .cw-node-heading`).first().click();
  };
  await pick(created.hopIds[0]);
  await zh.getByRole("button", { name: "从这一跳往后全部重做", exact: true }).waitFor();
  await pick(created.hopIds[1]);
  await zh.getByRole("button", { name: "只重做这一跳", exact: true }).waitFor();
  await zh.getByRole("button", { name: "选择重做范围", exact: true }).click();
  await zh.getByRole("dialog", { name: "选择重做范围", exact: true }).getByText("保留随机种子", { exact: true }).waitFor();
  await zh.keyboard.press("Escape");
  await zh.locator(`.react-flow__node[data-id="${created.hopIds[1]}"] .cw-node-version-button`).click();
  const history = zh.getByRole("dialog", { name: "节点历史版本", exact: true });
  await history.getByText("单跳编辑暂不能撤回：旧版本可以预览、对比和导出。", { exact: true }).waitFor();
  await history.getByText("成片当前使用", { exact: true }).waitFor();
  await history.getByText("第 3 版 · 只改本跳 · 前接缝帧一致 · 后接缝进入点需复核", { exact: true }).waitFor();
  assert.equal(await history.getByRole("button", { name: "应用到当前节点", exact: true }).count(), 0);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({ projectId, edits: edits.map((item) => item.path), counts: after }));
} finally {
  await browser.close();
  service.close();
}
