import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { launchBrowser } from "../engine.mjs";

const base = process.env.CREATION_WEB_URL ?? "http://127.0.0.1:5179";
const api = process.env.CREATION_API_URL ?? "http://127.0.0.1:8019";
const headers = { "X-OpenDirector-Request": "1", "Content-Type": "application/json" };
async function call(path, body, method = body ? "POST" : "GET") {
  const response = await fetch(api + path, { method, headers, ...(body ? { body: JSON.stringify(body) } : {}) });
  assert.ok(response.ok, await response.clone().text());
  return response.status === 204 ? null : response.json();
}
async function until(read, accepts, label) {
  const deadline = Date.now() + 30000;
  let value;
  do {
    value = await read();
    if (accepts(value)) return value;
    await new Promise((resolve) => setTimeout(resolve, 150));
  } while (Date.now() < deadline);
  throw Error(`${label}: ${JSON.stringify(value)}`);
}
assert.equal((await call("/api/creation-test-health")).httpGenerationFixture, true);

const pika = "/models/pika/pika_h3_flex_turbo_4step_ref2va.safetensors";
const scratch = await mkdtemp(join(tmpdir(), "opendirector-h3-weights-"));
const clip = join(scratch, "clip.mp4");
const made = spawnSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x48:d=0.5", "-pix_fmt", "yuv420p", clip]);
assert.equal(made.status, 0, made.stderr.toString());
const picture = spawnSync("ffmpeg", ["-v", "error", "-f", "lavfi", "-i", "color=c=red:s=320x320", "-frames:v", "1",
  "-f", "image2pipe", "-c:v", "png", "pipe:1"]);
assert.equal(picture.status, 0, picture.stderr.toString());
const fake = spawn(process.env.PYTHON ?? "python", ["tests/support/fake_omni_h3.py", "--video", clip, "--lora-path", pika,
  "--steps", "4", "--flow-shift", "12", "--audio-flow-shift", "3"], { stdio: ["ignore", "pipe", "inherit"] });
const [line] = await once(createInterface({ input: fake.stdout }), "line");
const omni = `http://127.0.0.1:${line.split(" ")[1]}`;
const posts = async () => (await (await fetch(`${omni}/_log`)).json()).posts;

const copy = {
  "en-US": { settings: "Settings", models: "Model connections", video: "Video model", manage: "Manage", save: "Save service",
    output: "References and output", heading: "H3 weights (LoRA and sampling)", add: "Add adapter", name: "Adapter name",
    path: "File path on the server", fill: "Fill from file name", steps: "Steps (num_inference_steps)", flow: "Flow shift",
    audio: "Audio flow shift", partition: "Server partition (--task-type)", detected: "Detected: Pika Flex Turbo",
    warning: /dedicated server whose --task-type matches the file/, label: "MiniMax-H3 · pika-4step · 4 steps",
    saved: "Saved on this device", adapter: "Video adapter", fast: "FastH3 keeps its fixed schedule. Declare an ordinary LoRA adapter only.",
    custom: "Custom output specs (off follows the adapter preset)", seconds: "Spec 1 durations", scale: "Scale",
    family: /FastH3 loads ordinary LoRA adapters only, so saving this acceleration file is refused/ },
  "zh-CN": { settings: "设置", models: "模型接入", video: "视频模型", manage: "管理", save: "保存服务",
    output: "参考与输出能力", heading: "H3 权重（LoRA 与采样）", add: "添加 LoRA", name: "LoRA 名称",
    path: "服务端文件路径", fill: "按文件名填写", steps: "步数（num_inference_steps）", flow: "流偏移",
    audio: "音频流偏移", partition: "服务分区（--task-type）", detected: "识别为：Pika Flex Turbo",
    warning: /--task-type 与文件一致/, label: "MiniMax-H3 · pika-4step · 4 步", saved: "已保存到本机", adapter: "视频适配方式",
    fast: "FastH3 使用固定的采样设置，只能填写一个普通 LoRA。", custom: "自定义输出规格（关闭时跟随适配预设）", seconds: "规格 1 时长",
    scale: "强度", family: /这个加速 LoRA 文件无法保存/ },
};
const browser = await launchBrowser();
const evidence = [];
try {
  for (const locale of ["en-US", "zh-CN"]) {
    const labels = copy[locale];
    const url = `${omni}/v1`;
    const [config] = await call("/api/model-configs/batch", { kind: "video", url, modelIds: ["MiniMaxAI/MiniMax-H3"], apiKey: "",
      protocol: "vllm_omni", connectionType: "self_hosted", authMode: "none", capabilityAutoCheck: false });
    const page = await browser.newPage({ locale, viewport: { width: 1500, height: 1100 } });
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("request", (request) => {
      const session = request.headers()["x-opendirector-session"];
      if (session) headers["X-OpenDirector-Session"] = session;
    });
    await page.addInitScript((locale) => {
      localStorage.setItem("opendirector.locale.v1", locale);
      localStorage.setItem("opendirector.modelSetup.v1", "dismissed");
    }, locale);
    const projectId = crypto.randomUUID(), project = `/api/creation/projects/${projectId}`;
    await call(project + "/commands", { type: "project.create", projectId, commandId: crypto.randomUUID(),
      payload: { name: `H3 weights ${locale}` } });
    await page.goto(`${base}/ai-tool/ai-canvas/${projectId}`);
    await page.getByText(labels.saved, { exact: true }).waitFor();

    const openService = async () => {
      await page.getByRole("button", { name: labels.settings, exact: true }).click();
      await page.getByRole("button", { name: labels.models, exact: true }).click();
      await page.locator(".cw-model-setup-row").filter({ hasText: labels.video }).getByRole("button").click();
      await page.locator(".cw-model-service").filter({ hasText: url }).getByRole("button", { name: labels.manage, exact: true }).click();
      await page.locator(".cw-model-row-toggle").first().click();
      await page.locator("details.cw-model-capability-card > summary").filter({ hasText: labels.output }).click();
    };
    await openService();
    const weights = page.locator("details.cw-h3-weights");
    await weights.locator("summary").filter({ hasText: labels.heading }).click();
    await weights.getByRole("button", { name: labels.add, exact: true }).click();
    await weights.getByLabel(labels.name, { exact: true }).fill("pika-4step");
    await weights.getByLabel(labels.path, { exact: true }).fill(pika);
    await weights.getByRole("button", { name: labels.fill, exact: true }).click();
    await until(() => weights.getByLabel(labels.steps, { exact: true }).inputValue(), (value) => value === "4", "filled steps");
    await weights.getByText(labels.detected, { exact: true }).waitFor();
    assert.equal(await weights.getByRole("button", { name: labels.add, exact: true }).count(), 0);
    assert.equal(await weights.getByLabel(labels.flow, { exact: true }).inputValue(), "12");
    assert.equal(await weights.getByLabel(labels.audio, { exact: true }).inputValue(), "3");
    assert.equal(await weights.locator("label").filter({ hasText: labels.partition }).locator("select").inputValue(), "ref2va");
    await weights.getByText(labels.warning).waitFor();
    const save = page.getByRole("button", { name: labels.save, exact: true });
    const card = page.locator("details.cw-model-capability-card");
    const custom = card.getByLabel(labels.custom, { exact: true });
    const seconds = card.getByLabel(labels.seconds, { exact: true });
    const capabilityAlert = card.locator(":scope > fieldset > p[role=alert]");
    const steps = weights.getByLabel(labels.steps, { exact: true });
    await steps.fill("4.5");
    await weights.getByRole("alert").waitFor();
    await until(() => save.isEnabled(), (enabled) => !enabled, "invalid steps block the save");
    await custom.check();
    assert.equal(await save.isEnabled(), false, "a valid capabilities edit kept the weights error");
    const durations = await seconds.inputValue();
    await seconds.fill("x");
    await capabilityAlert.waitFor();
    await steps.fill("4");
    await weights.getByRole("alert").waitFor({ state: "detached" });
    assert.equal(await save.isEnabled(), false, "a valid weights edit kept the capabilities error");
    await seconds.fill(durations);
    await capabilityAlert.waitFor({ state: "detached" });
    await custom.uncheck();
    await until(() => save.isEnabled(), Boolean, "both editors valid");
    const layout = await weights.evaluate((section) => {
      const list = section.closest(".cw-model-options");
      const box = section.getBoundingClientRect(), frame = list.getBoundingClientRect();
      const row = section.closest(".cw-model-option").getBoundingClientRect();
      return { inside: box.top >= frame.top - 1 && box.bottom <= frame.bottom + 1 && row.top >= frame.top - 1,
        scrolls: list.scrollHeight > list.clientHeight + 1 };
    });
    assert.deepEqual(layout, { inside: true, scrolls: false }, "the model list cuts the weights section");
    if (process.env.CREATION_SCREENSHOTS) {
      await mkdir(process.env.CREATION_SCREENSHOTS, { recursive: true });
      await weights.screenshot({ path: join(process.env.CREATION_SCREENSHOTS, `h3-weights-settings-${locale}.png`) });
    }
    await save.click();
    const declared = { partition: "ref2va", lora: [{ name: "pika-4step", path: pika, scale: 1 }],
      numInferenceSteps: 4, flowShift: 12, audioFlowShift: 3 };
    const saved = await until(() => call("/api/model-configs"), (list) =>
      list.find((item) => item.id === config.id)?.videoWeights, "saved weights");
    assert.deepEqual(saved.find((item) => item.id === config.id).videoWeights, declared);
    assert.deepEqual(saved.find((item) => item.id === config.id).inputRules.videoModes, ["reference", "continuation"]);
    await page.keyboard.press("Escape");
    await page.reload();
    await page.getByText(labels.saved, { exact: true }).waitFor();
    await openService();
    await until(() => weights.getByLabel(labels.steps, { exact: true }).inputValue(), (value) => value === "4", "reopened steps");
    assert.equal(await weights.getByLabel(labels.path, { exact: true }).inputValue(), pika);
    assert.equal(await weights.locator("label").filter({ hasText: labels.partition }).locator("select").inputValue(), "ref2va");
    assert.deepEqual(await weights.locator(".cw-h3-weights-tasks input").evaluateAll((boxes) => boxes.map((box) => box.disabled)),
      [true, true, false], "the ref2va partition offers only its own task");
    if (process.env.CREATION_SCREENSHOTS)
      await weights.screenshot({ path: join(process.env.CREATION_SCREENSHOTS, `h3-weights-reopened-${locale}.png`) });
    await page.keyboard.press("Escape");

    await page.getByLabel(locale === "en-US" ? "Choose local asset files" : "选择本地素材文件", { exact: true })
      .setInputFiles({ name: "subject.png", mimeType: "image/png", buffer: picture.stdout });
    const uploaded = await until(() => call(project), (s) => s.canvasItems.length === 1, "uploaded image");
    const target = await page.evaluate(async ({ projectId, configId, sourceId }) => {
      const { creationClient } = await import("/src/backend/creationClient.ts");
      const client = creationClient(projectId);
      await client.refresh();
      const specId = crypto.randomUUID(), itemId = crypto.randomUUID();
      const receipt = await client.command("canvas.createGeneration", {
        spec: { id: specId, projectId, kind: "video", purpose: "generation", modelConfigId: configId,
          prompt: "The subject turns to the camera", parameters: { videoMode: "reference", durationSeconds: 5 } },
        item: { id: itemId, projectId, kind: "video", position: { x: 420, y: 0 }, binding: { role: "generation", objectRef: { id: specId } } },
        references: [{ id: crypto.randomUUID(), projectId, targetSpecId: specId, role: "reference", order: 0,
          binding: "follow_current", source: { id: sourceId } }],
      });
      if (receipt.status !== "applied") throw Error(JSON.stringify(receipt));
      return { specId, itemId };
    }, { projectId, configId: config.id, sourceId: uploaded.canvasItems[0].id });
    const composer = page.locator(".cw-generation-composer");
    await page.locator(".cw-workspace").focus();
    await page.keyboard.press("Shift+1");
    await page.locator(`.react-flow__node[data-id="${target.itemId}"]`).click();
    await composer.waitFor();
    await composer.getByText(labels.label).first().waitFor();
    const before = (await posts()).length;
    await composer.locator("button.cw-run-button").click();
    const done = await until(() => call(project), (s) => s.jobs.some((job) => job.inputSnapshot.spec.id === target.specId
      && ["succeeded", "failed"].includes(job.status)), "weighted job");
    const job = done.jobs.find((item) => item.inputSnapshot.spec.id === target.specId);
    assert.equal(job.status, "succeeded", JSON.stringify(job.errorDetails));
    const sent = (await posts()).slice(before);
    assert.equal(sent.length, 1);
    const { fields } = sent[0];
    assert.deepEqual(JSON.parse(fields.lora), { name: "pika-4step", path: pika, scale: 1 });
    assert.equal(fields.num_inference_steps, "4");
    assert.equal(fields.flow_shift, "12.0");
    assert.deepEqual(JSON.parse(fields.extra_params), { task: "ref2va", audio_flow_shift: 3 });
    assert.deepEqual(job.adapterParameters.h3Weights, { id: job.adapterParameters.h3Weights.id, ...declared });
    assert.equal(job.execution.numInferenceSteps, 4);
    await page.locator(`.react-flow__node[data-id="${target.itemId}"] video.cw-video-preview`).waitFor();
    if (process.env.CREATION_SCREENSHOTS)
      await page.screenshot({ path: join(process.env.CREATION_SCREENSHOTS, `h3-weights-run-${locale}.png`) });
    await openService();
    await page.locator("details.cw-h3-weights").waitFor();
    await page.locator("label").filter({ hasText: labels.adapter }).locator("select").selectOption("fasth3");
    await page.locator("details.cw-h3-weights").getByText(labels.fast, { exact: true }).waitFor();
    const family = page.locator("details.cw-h3-weights").getByText(labels.family);
    await family.waitFor();
    await page.locator("details.cw-h3-weights").getByLabel(labels.path, { exact: true }).fill("/models/ink_style.safetensors");
    await family.waitFor({ state: "detached" });
    await page.getByRole("button", { name: labels.save, exact: true }).click();
    const fast = await until(() => call("/api/model-configs"), (list) =>
      list.find((item) => item.id === config.id)?.videoAdapter === "fasth3", "FastH3 adapter");
    assert.deepEqual(fast.find((item) => item.id === config.id).videoWeights,
      { lora: [{ name: "pika-4step", path: "/models/ink_style.safetensors", scale: 1 }] });
    await page.keyboard.press("Escape");
    await openService();
    const adapter = page.locator("label").filter({ hasText: labels.adapter }).locator("select");
    await weights.waitFor();
    await adapter.selectOption("minimax_h3");
    await weights.getByLabel(labels.steps, { exact: true }).fill("4.5");
    await weights.getByRole("alert").waitFor();
    await adapter.selectOption("fasth3");
    await weights.getByText(labels.fast, { exact: true }).waitFor();
    await weights.getByLabel(labels.scale, { exact: true }).fill("2");
    await until(() => save.isEnabled(), Boolean, "a field FastH3 hides keeps no error");
    assert.equal(await weights.getByRole("alert").count(), 0);
    await page.keyboard.press("Escape");
    await openService();
    await page.locator("details.cw-h3-weights").waitFor();
    await page.locator("label").filter({ hasText: labels.adapter }).locator("select").selectOption("standard");
    await page.locator("details.cw-h3-weights").waitFor({ state: "detached" });
    await page.getByRole("button", { name: labels.save, exact: true }).click();
    const cleared = await until(() => call("/api/model-configs"), (list) =>
      list.find((item) => item.id === config.id)?.videoAdapter === "standard", "adapter change");
    assert.equal("videoWeights" in cleared.find((item) => item.id === config.id), false);
    assert.deepEqual(errors, []);
    evidence.push({ locale, config: config.id, job: job.id, lora: fields.lora, steps: fields.num_inference_steps,
      flowShift: fields.flow_shift, extra: fields.extra_params });
    await page.close();
    await call(`/api/model-configs/${config.id}`, null, "DELETE");
  }
  if (process.env.CREATION_SCREENSHOTS)
    await writeFile(join(process.env.CREATION_SCREENSHOTS, "h3-weights.json"), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify(evidence));
} finally {
  await browser.close();
  fake.kill();
  await rm(scratch, { recursive: true, force: true });
}
