import assert from "node:assert/strict";
import test from "node:test";
import {
  applyPrefill,
  fastH3Weights,
  h3WeightsDraft,
  h3WeightsFromDraft,
  partitionTasks,
  profileDraft,
  weightsForProfile,
  weightsLabel,
} from "../../../apps/web/src/backend/h3Weights.ts";
import { ApiError } from "../../../apps/web/src/backend/api.ts";
import { readH3WeightPreset, rejectedEntryCodes } from "../../../apps/web/src/backend/models.ts";
import { modelLabel } from "../../../apps/web/src/backend/rules.ts";
import { setActiveLocale } from "../../../apps/web/src/i18n/messages.ts";

const pika = {
  partition: "ref2va" as const,
  lora: [{ name: "pika-4step", path: "/models/pika_h3_flex_turbo_4step_ref2va.safetensors", scale: 1 }],
  numInferenceSteps: 4,
  flowShift: 12,
  audioFlowShift: 3,
};

test("an empty draft declares no weights and a saved declaration round-trips", () => {
  assert.equal(h3WeightsFromDraft(h3WeightsDraft(null)), null);
  assert.deepEqual(h3WeightsFromDraft(h3WeightsDraft(pika)), pika);
  const merged = { ...h3WeightsDraft(pika), merged: true, tasks: ["ref2va" as const], sampler: "euler" as const };
  assert.deepEqual(h3WeightsFromDraft(merged), { ...pika, tasks: ["ref2va"], delivery: "server_merged", sampler: "euler" });
});

test("invalid numbers and half-filled adapters are reported, not saved", () => {
  setActiveLocale("en-US");
  for (const patch of [{ steps: "4.5" }, { steps: "0" }, { steps: "1001" }, { flowShift: "-6" }, { flowShift: "500" },
    { audioFlowShift: "x" }]) {
    assert.throws(() => h3WeightsFromDraft({ ...h3WeightsDraft(pika), ...patch }),
      /Steps must be a whole number from 1 to 1000; shifts must be above 0 and at most 100/);
  }
  assert.equal(h3WeightsFromDraft({ ...h3WeightsDraft(pika), flowShift: "100" })?.flowShift, 100);
  setActiveLocale("zh-CN");
  assert.throws(() => h3WeightsFromDraft({ ...h3WeightsDraft(pika), flowShift: "500" }), /流偏移须大于 0 且不超过 100/);
  setActiveLocale("en-US");
  assert.throws(() => h3WeightsFromDraft({ ...h3WeightsDraft(null), lora: [{ name: "", path: "/m/a.safetensors", scale: "1" }] }),
    /needs both a name and a server file path/);
  assert.throws(() => h3WeightsFromDraft({ ...h3WeightsDraft(pika), lora: [{ ...h3WeightsDraft(pika).lora[0], scale: "11" }] }),
    /scales 0–10/);
});

test("a FastH3 connection keeps only the declared adapter", () => {
  assert.deepEqual(fastH3Weights(pika), { lora: pika.lora });
  assert.equal(fastH3Weights({ partition: "ref2va", numInferenceSteps: 4 }), null);
  assert.equal(fastH3Weights(null), null);
});

test("a preset prefill keeps the adapters and the delivery the user chose", () => {
  const draft = { ...h3WeightsDraft({ lora: pika.lora }), merged: true };
  const filled = applyPrefill(draft, { partition: "ref2va", numInferenceSteps: 4, flowShift: 12, audioFlowShift: 3 });
  assert.deepEqual(h3WeightsFromDraft(filled), { ...pika, delivery: "server_merged" });
});

test("the editor keeps only what the connection's profile can carry", () => {
  assert.deepEqual(weightsForProfile("vllm-omni-h3", pika), pika);
  assert.deepEqual(weightsForProfile("fasth3-omni", pika), { lora: pika.lora });
  assert.equal(weightsForProfile("fasth3-omni", { partition: "ref2va", numInferenceSteps: 4 }), null);
  assert.equal(weightsForProfile("standard-video", pika), null);
  assert.equal(weightsForProfile("vllm-omni-h3", null), null);
});

test("entering FastH3 replaces the draft, so a hidden invalid field no longer blocks the save", () => {
  const adapterOnly = { lora: pika.lora };
  const entered = profileDraft("vllm-omni-h3", "fasth3-omni", adapterOnly);
  assert.deepEqual(entered, { weights: adapterOnly, draft: h3WeightsDraft(adapterOnly) });
  assert.equal(h3WeightsFromDraft(entered.draft!)?.numInferenceSteps, undefined);
  assert.deepEqual(profileDraft("vllm-omni-h3", "fasth3-omni", pika).weights, adapterOnly);
  assert.deepEqual(profileDraft(null, "fasth3-omni", null), { weights: null, draft: h3WeightsDraft(null) });
  assert.equal(profileDraft("fasth3-omni", "fasth3-omni", adapterOnly).draft, null);
  assert.equal(profileDraft("vllm-omni-h3", "vllm-omni-h3", pika).draft, null);
  assert.equal(profileDraft("fasth3-omni", "vllm-omni-h3", adapterOnly).draft, null);
});

test("each partition offers only the tasks it serves", () => {
  assert.deepEqual(partitionTasks(""), ["t2va", "fl2va", "ref2va"]);
  assert.deepEqual(partitionTasks("combined"), ["t2va", "fl2va", "ref2va"]);
  assert.deepEqual(partitionTasks("fl2va"), ["t2va", "fl2va"]);
  assert.deepEqual(partitionTasks("ref2va"), ["ref2va"]);
});

test("a prefill that sets a partition clears tasks the user ticked for another one", () => {
  const draft = h3WeightsDraft({ partition: "fl2va", tasks: ["t2va"], lora: pika.lora });
  const filled = h3WeightsFromDraft(applyPrefill(draft, { partition: "ref2va", numInferenceSteps: 4 }));
  assert.deepEqual(filled, { partition: "ref2va", lora: pika.lora, numInferenceSteps: 4 });
  const kept = h3WeightsFromDraft(applyPrefill(draft, { numInferenceSteps: 4 }));
  assert.deepEqual(kept?.tasks, ["t2va"]);
  const listed = h3WeightsFromDraft(applyPrefill(draft, { partition: "fl2va", tasks: ["t2va", "fl2va"] }));
  assert.deepEqual(listed?.tasks, ["t2va", "fl2va"]);
});

test("model labels name the adapter and its steps in both languages", () => {
  setActiveLocale("en-US");
  assert.equal(modelLabel({ modelId: "MiniMaxAI/MiniMax-H3", videoWeights: pika }), "MiniMax-H3 · pika-4step · 4 steps");
  assert.equal(weightsLabel({ partition: "fl2va" }), "base");
  assert.equal(modelLabel({ modelId: "MiniMaxAI/MiniMax-H3" }), "MiniMax-H3");
  setActiveLocale("zh-CN");
  assert.equal(modelLabel({ modelId: "MiniMaxAI/MiniMax-H3", videoWeights: pika }), "MiniMax-H3 · pika-4step · 4 步");
  assert.equal(weightsLabel({ numInferenceSteps: 8 }), "原版 · 8 步");
});


test("the preset read sends only the fields that choose the profile, never the API key", async () => {
  const original = globalThis.fetch;
  const sent: { url: string; body: unknown }[] = [];
  globalThis.fetch = async (url, options) => {
    sent.push({ url: String(url), body: JSON.parse(options!.body as string) });
    return Response.json({ profile: "vllm-omni-h3", preset: null, prefill: {}, warnings: [] });
  };
  const connection = {
    kind: "video" as const, url: "http://gpu-box:8000/v1", modelId: "MiniMaxAI/MiniMax-H3", apiKey: "secret-token",
    nextLabsToken: "next-token", connectionType: "self_hosted" as const, protocol: "vllm_omni" as const,
    authMode: "bearer" as const, proxyMode: "direct" as const, videoAdapter: "minimax_h3" as const,
    videoCapabilities: null, capabilityAutoCheck: false, videoWeights: pika,
  };
  try {
    await readH3WeightPreset(connection);
    assert.equal(sent.length, 1);
    assert.match(sent[0].url, /\/model-configs\/h3-weights$/);
    assert.deepEqual(sent[0].body, {
      kind: "video", url: "http://gpu-box:8000/v1", modelId: "MiniMaxAI/MiniMax-H3", videoAdapter: "minimax_h3",
      protocol: "vllm_omni", connectionType: "self_hosted", videoWeights: pika,
    });
  } finally {
    globalThis.fetch = original;
  }
});

test("a connection whose every entry is refused keeps each entry's own reason", () => {
  const rejected = [{ kind: "video", code: "h3_partition_conflict", message: "一个服务地址只能声明一个 H3 分区" }];
  assert.deepEqual(rejectedEntryCodes(new ApiError("none saved", 400, "connection_entries_rejected", { rejected })),
    { video: "h3_partition_conflict" });
  assert.deepEqual(rejectedEntryCodes(new ApiError("none saved", 400, "connection_entries_rejected")), {});
  assert.equal(rejectedEntryCodes(new ApiError("down", 502, "operation_rejected")), null);
  assert.equal(rejectedEntryCodes(new Error("offline")), null);
});
