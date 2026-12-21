import type { VideoWeights } from "../contracts/generated.ts";
import { RULE_FACTS } from "../contracts/ruleFacts.generated.ts";
import { tNow } from "../i18n/messages.ts";
import type { MessageKey } from "../i18n/types.ts";

export type H3Task = "t2va" | "fl2va" | "ref2va";
export type H3Partition = NonNullable<VideoWeights["partition"]>;
export type H3Sampler = NonNullable<VideoWeights["sampler"]>;
export const H3_TASKS: readonly H3Task[] = ["t2va", "fl2va", "ref2va"];
export const H3_PARTITIONS: readonly H3Partition[] = ["fl2va", "ref2va", "combined"];
export const H3_SAMPLERS: readonly H3Sampler[] = ["euler", "res_multistep", "heun", "dpmpp_2m"];

export interface H3LoraDraft {
  name: string;
  path: string;
  scale: string;
}

export interface H3WeightsDraft {
  partition: H3Partition | "";
  tasks: H3Task[];
  merged: boolean;
  lora: H3LoraDraft[];
  steps: string;
  flowShift: string;
  audioFlowShift: string;
  sampler: H3Sampler | "";
}

export interface H3WeightPreset {
  profile: string;
  preset: string | null;
  prefill: Partial<VideoWeights>;
  warnings: string[];
}

const text = (value: number | null | undefined) => (value == null ? "" : String(value));

export function h3WeightsDraft(weights: VideoWeights | null | undefined): H3WeightsDraft {
  return {
    partition: weights?.partition ?? "",
    tasks: [...(weights?.tasks ?? [])],
    merged: weights?.delivery === "server_merged",
    lora: (weights?.lora ?? []).map((item) => ({ name: item.name, path: item.path, scale: text(item.scale ?? 1) })),
    steps: text(weights?.numInferenceSteps),
    flowShift: text(weights?.flowShift),
    audioFlowShift: text(weights?.audioFlowShift),
    sampler: weights?.sampler ?? "",
  };
}

const numberError = () => new Error(tNow("errors.h3Weights.number", {
  steps: RULE_FACTS.h3WeightStepsMax, shift: RULE_FACTS.h3WeightShiftMax, scale: RULE_FACTS.h3LoraScaleMax }));

function number(value: string, integer = false) {
  if (!value.trim()) return undefined;
  const parsed = Number(value);
  const maximum = integer ? RULE_FACTS.h3WeightStepsMax : RULE_FACTS.h3WeightShiftMax;
  if (!Number.isFinite(parsed) || parsed <= 0 || parsed > maximum || (integer && !Number.isInteger(parsed)))
    throw numberError();
  return parsed;
}

export function h3WeightsFromDraft(draft: H3WeightsDraft): VideoWeights | null {
  const lora = draft.lora
    .filter((item) => item.name.trim() || item.path.trim())
    .map((item) => {
      const scale = item.scale.trim() ? Number(item.scale) : 1;
      if (!item.name.trim() || !item.path.trim()) throw new Error(tNow("errors.h3Weights.adapter"));
      if (!Number.isFinite(scale) || scale < 0 || scale > RULE_FACTS.h3LoraScaleMax) throw numberError();
      return { name: item.name.trim(), path: item.path.trim(), scale };
    });
  const weights: VideoWeights = {
    ...(draft.partition ? { partition: draft.partition } : {}),
    ...(draft.tasks.length ? { tasks: H3_TASKS.filter((task) => draft.tasks.includes(task)) } : {}),
    ...(draft.merged ? { delivery: "server_merged" as const } : {}),
    ...(lora.length ? { lora } : {}),
    ...(number(draft.steps, true) !== undefined ? { numInferenceSteps: number(draft.steps, true) } : {}),
    ...(number(draft.flowShift) !== undefined ? { flowShift: number(draft.flowShift) } : {}),
    ...(number(draft.audioFlowShift) !== undefined ? { audioFlowShift: number(draft.audioFlowShift) } : {}),
    ...(draft.sampler ? { sampler: draft.sampler } : {}),
  };
  return Object.keys(weights).length ? weights : null;
}

export const fastH3Weights = (weights: VideoWeights | null | undefined): VideoWeights | null =>
  weights?.lora?.length ? { lora: weights.lora } : null;

export const H3_PROFILES: ReadonlySet<string> = new Set(["vllm-omni-h3", "fasth3-omni"]);

export function weightsForProfile(profile: string, weights: VideoWeights | null | undefined): VideoWeights | null {
  if (!weights || !H3_PROFILES.has(profile)) return null;
  return profile === "fasth3-omni" ? fastH3Weights(weights) : weights;
}

export function profileDraft(
  previous: string | null,
  profile: string,
  weights: VideoWeights | null | undefined,
): { weights: VideoWeights | null; draft: H3WeightsDraft | null } {
  const next = weightsForProfile(profile, weights);
  const narrowed = Boolean(weights) && JSON.stringify(next) !== JSON.stringify(weights);
  return { weights: next, draft: narrowed || (profile === "fasth3-omni" && previous !== profile) ? h3WeightsDraft(next) : null };
}

export const partitionTasks = (partition: H3WeightsDraft["partition"]): readonly H3Task[] =>
  RULE_FACTS.h3PartitionTasks[partition];

export function applyPrefill(draft: H3WeightsDraft, prefill: Partial<VideoWeights>): H3WeightsDraft {
  const current = h3WeightsFromDraft(draft);
  const kept = prefill.partition && !prefill.tasks ? { ...current, tasks: undefined } : current;
  const filled = h3WeightsDraft({ ...kept, ...prefill });
  return { ...filled, merged: draft.merged };
}

export function weightsLabel(weights: VideoWeights | null | undefined) {
  if (!weights) return "";
  const name = weights.lora?.[0]?.name ?? tNow("models.weights.label.base");
  const steps = weights.numInferenceSteps;
  return steps ? `${name} · ${tNow("models.weights.label.steps", { count: steps })}` : name;
}

export const presetKey = (preset: string) => `models.weights.preset.${preset}` as MessageKey;
export const warningKey = (code: string) => `models.weights.warning.${code}` as MessageKey;
