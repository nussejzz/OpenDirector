/** Long-video boards on the canvas: which row a node is, how it may regenerate and its seams. */
import type { CanvasItem, ProjectSnapshot } from "../contracts/generated.ts";
import { RULE_FACTS } from "../contracts/ruleFacts.generated.ts";
import { displayedAssetId } from "../backend/creationClient.ts";
import { incomingReferenceNodes } from "./generationReferenceContent.ts";
import type { CanvasDocument, CanvasNode } from "./model.ts";
import type { MessageKey } from "../i18n/types.ts";
import type { ModelConfig } from "../backend/rules.ts";

export type LongVideoMarker = NonNullable<CanvasNode["longVideo"]>;
export type LongVideoScope = "hop" | "onward";
export type LongVideoSeed = "new" | "keep";
export interface LongVideoRunOptions {
  longVideoScope?: LongVideoScope;
  longVideoSeed?: LongVideoSeed;
}
export interface LongVideoRow {
  hop: number;
  rows: number;
  boardId: string;
  finalId: string;
  hasVideo: boolean;
}
export interface HopScopes {
  primary: LongVideoScope;
  hop: "enabled" | "disabled" | "first";
}
export type SeamState = "match" | "mismatch" | "review" | "unchecked";
export interface SeamStatus {
  status: SeamState;
  revision?: number;
  /** null: the row has no seam on that side. */
  head?: SeamState | null;
  tail?: SeamState | null;
}

const RANK: Record<SeamState, number> = { match: 0, unchecked: 1, review: 2, mismatch: 3 };
const CHECKED = new Set(["match", "mismatch", "review"]);

export function longVideoMarker(value: unknown): LongVideoMarker | undefined {
  if (!value || typeof value !== "object") return undefined;
  const { role, hop } = value as { role?: unknown; hop?: unknown };
  if (role === "board" && (hop === undefined || hop === null)) return { role };
  if (role === "row" && Number.isSafeInteger(hop) && (hop as number) >= 0) return { role, hop: hop as number };
  return undefined;
}

function generationVideo(node: CanvasNode) {
  return node.type === "video" && Boolean(node.data.settings);
}

/** The board a final or hop video node belongs to, or null for any other node. */
export function boardMemberOf(document: CanvasDocument, nodeId: string) {
  const nodes = new Map(document.nodes.map((node) => [node.id, node]));
  const node = nodes.get(nodeId);
  const parent = node?.parentId ? nodes.get(node.parentId) : undefined;
  if (!node || !generationVideo(node) || parent?.type !== "group" || !parent.longVideo) return null;
  const board = parent.longVideo.role === "board" ? parent : parent.parentId ? nodes.get(parent.parentId) : undefined;
  if (board?.type !== "group" || board.longVideo?.role !== "board") return null;
  const finals = document.nodes.filter((item) => item.parentId === board.id && generationVideo(item));
  if (finals.length !== 1 || (parent === board && finals[0]!.id !== node.id)) return null;
  const rows = document.nodes.filter((item) => item.parentId === board.id && item.type === "group" &&
    item.longVideo?.role === "row").length;
  return { boardId: board.id, finalId: finals[0]!.id, hop: parent === board ? null : parent.longVideo.hop ?? null, rows };
}

/** Whether a group's pipeline would reach a board's video node: a board, a row, or a group holding one. */
export function containsBoardVideo(document: CanvasDocument, groupId: string) {
  const nodes = new Map(document.nodes.map((node) => [node.id, node]));
  if (nodes.get(groupId)?.longVideo) return true;
  const inside = (node: CanvasNode) => {
    const seen = new Set<string>();
    for (let id = node.parentId; id && !seen.has(id); id = nodes.get(id)?.parentId) {
      if (id === groupId) return true;
      seen.add(id);
    }
    return false;
  };
  return document.nodes.some((node) => generationVideo(node) && inside(node) && boardMemberOf(document, node.id));
}

/** Whether a generation item's active references include a video, counted as the board run counts them. */
export function referencesVideo(snapshot: ProjectSnapshot, itemId: string): boolean | undefined {
  const items = new Map(snapshot.canvasItems.map((item) => [item.id, item]));
  const binding = items.get(itemId)?.binding;
  const specId = binding?.role === "generation" ? binding.objectRef.id : binding?.role === "empty" ? binding.draftSpec?.id : undefined;
  if (!specId) return undefined;
  return snapshot.references.some((ref) => {
    if (!ref.active || ref.targetSpecId !== specId) return false;
    if (ref.binding === "pinned") return ref.source.kind === "video";
    const source = items.get(ref.source.id);
    if (source?.kind !== "subject") return source?.kind === "video";
    const subject = snapshot.editorDocuments.find((value) => source.binding.role === "editor" &&
      value.id === source.binding.objectRef.id);
    return subject?.kind === "subject" &&
      [subject.data.main, ...subject.data.auxiliaries, subject.data.voice].some((asset) => asset?.kind === "video");
  });
}

/** The row a hop video node regenerates, or null when the node is not a board row's hop. */
export function boardRowOf(document: CanvasDocument, nodeId: string, snapshot?: ProjectSnapshot): LongVideoRow | null {
  const member = boardMemberOf(document, nodeId);
  if (!member || member.hop === null) return null;
  const hasVideo = (snapshot ? referencesVideo(snapshot, member.finalId) : undefined) ??
    incomingReferenceNodes(document, member.finalId, true).some((node) => node.type === "video");
  return { hop: member.hop, rows: member.rows, boardId: member.boardId, finalId: member.finalId, hasVideo };
}

/** Which scope a row's run button starts and whether "this hop only" is offered. */
export function hopScopes(row: Pick<LongVideoRow, "hop" | "rows" | "hasVideo">): HopScopes {
  if (row.hasVideo) return { primary: "onward", hop: "disabled" };
  if (row.rows === 1) return { primary: "onward", hop: "enabled" };
  if (row.hop === 0) return { primary: "onward", hop: "first" };
  return { primary: "hop", hop: "enabled" };
}

/** What "this hop only" keeps on a row, and whether the row's end joins a next hop. */
export function hopNotes(row: Pick<LongVideoRow, "hop" | "rows" | "hasVideo">): { hint: MessageKey; joinsNext: boolean } {
  const joinsNext = row.hop + 1 < row.rows;
  const hint: MessageKey = row.hasVideo
    ? "generation.longVideo.hopDisabledVideo"
    : row.rows === 1
      ? "generation.longVideo.hopHintSingle"
      : joinsNext
        ? "generation.longVideo.hopHint"
        : "generation.longVideo.hopHintLast";
  return { hint, joinsNext };
}

/** The submission a row's scope starts; the seed choice applies to this hop only. */
export function runOptions(scope: LongVideoScope, keepSeed: boolean): LongVideoRunOptions {
  return scope === "hop" ? { longVideoScope: "hop", longVideoSeed: keepSeed ? "keep" : "new" } : { longVideoScope: "onward" };
}

export function hopFrames(hasVideo: boolean): readonly [number, number] {
  const [first, step] = RULE_FACTS.h3LongVideoHopFrames[hasVideo ? "video" : "image"];
  return [first, step];
}

export function hopSeconds(hasVideo: boolean) {
  const [first, step] = hopFrames(hasVideo);
  return { first: first / RULE_FACTS.h3LongVideoFps, step: step / RULE_FACTS.h3LongVideoFps };
}

export function boardSeconds(rows: number, hasVideo: boolean) {
  const [first, step] = hopFrames(hasVideo);
  return (first + step * Math.max(0, rows - 1)) / RULE_FACTS.h3LongVideoFps;
}

export function boardRowLimit(hasVideo: boolean): number {
  return RULE_FACTS.h3LongVideoRowLimit[hasVideo ? "video" : "image"];
}

/** A typed long-video seed: undefined when cleared, null when it is not a whole number below the service limit. */
export function parseSeed(text: string): number | undefined | null {
  const value = text.trim();
  if (!value) return undefined;
  if (!/^\d{1,10}$/.test(value)) return null;
  const seed = Number(value);
  return seed < RULE_FACTS.h3LongVideoSeedLimit ? seed : null;
}

function worst(states: readonly SeamState[]): SeamState {
  return states.reduce<SeamState>((value, state) => RANK[state] > RANK[value] ? state : value, "match");
}

function seamList(facts: unknown) {
  const seams = facts && typeof facts === "object" ? (facts as { seams?: unknown }).seams : undefined;
  return Array.isArray(seams) ? seams.filter((seam): seam is { hop: number; status: SeamState } =>
    Boolean(seam) && typeof seam === "object" && Number.isSafeInteger(seam.hop) && CHECKED.has(seam.status)) : null;
}

/** A final video's seams around one row (or all of them for the final node), worst first. */
export function seamStatusFor(row: { hop: number; rows: number } | null, facts: unknown): SeamStatus {
  const revision = facts && typeof facts === "object" ? (facts as { revision?: unknown }).revision : undefined;
  const base = Number.isSafeInteger(revision) ? { revision: revision as number } : {};
  const seams = seamList(facts);
  const at = (hop: number): SeamState => seams?.find((seam) => seam.hop === hop)?.status ?? "unchecked";
  if (!row) {
    const states = seams?.map((seam) => seam.status) ?? [];
    return { ...base, status: seams && states.length ? worst(states) : "unchecked" };
  }
  const head = row.hop > 0 ? at(row.hop) : null;
  const tail = row.hop + 1 < row.rows ? at(row.hop + 1) : null;
  const sides = [head, tail].filter((state): state is SeamState => state !== null);
  return { ...base, status: sides.length ? worst(sides) : "unchecked", head, tail };
}

function shownAsset(snapshot: ProjectSnapshot, item: CanvasItem) {
  return displayedAssetId(item, (specId) => {
    const spec = snapshot.generationSpecs.find((value) => value.id === specId);
    return snapshot.results.find((result) => result.id === spec?.currentResultId)?.asset.assetId;
  });
}

function shownJobFacts(snapshot: ProjectSnapshot, assetId: string) {
  const result = snapshot.results.find((value) => value.asset.assetId === assetId);
  const job = result ? snapshot.jobs.find((value) => value.id === result.jobId) : undefined;
  return job?.technicalCheck?.facts?.h3LongVideo;
}

/** Seam badges of every board's final node and hop nodes, from the final video each board shows. */
export function seamBadges(snapshot: ProjectSnapshot): Map<string, SeamStatus> {
  const badges = new Map<string, SeamStatus>();
  const items = snapshot.canvasItems.filter((item) => item.visible);
  const groups = new Map(items.flatMap((item) => item.kind === "group" && item.longVideo ? [[item.id, item]] : []));
  const videos = items.filter((item) => item.kind === "video" && item.binding.role === "generation");
  for (const board of groups.values()) {
    if (board.kind !== "group" || board.longVideo?.role !== "board") continue;
    const finals = videos.filter((item) => item.parentId === board.id);
    const rows = [...groups.values()].filter((group) => group.parentId === board.id && group.kind === "group" &&
      group.longVideo?.role === "row");
    const shown = finals.length === 1 ? shownAsset(snapshot, finals[0]!) : undefined;
    if (!shown || rows.length < 2) continue;
    const facts = shownJobFacts(snapshot, shown);
    badges.set(finals[0]!.id, seamStatusFor(null, facts));
    for (const group of rows) {
      const hop = group.kind === "group" ? group.longVideo?.hop : undefined;
      const node = videos.filter((item) => item.parentId === group.id);
      if (typeof hop === "number" && node.length === 1)
        badges.set(node[0]!.id, seamStatusFor({ hop, rows: rows.length }, facts));
    }
  }
  return badges;
}

export interface LongVideoVersion {
  revision: number | null;
  scope: "create" | "hop" | "onward";
  hop: number | null;
  seams?: unknown;
  inFinal: boolean;
}

/** The seams a board version recorded: each side of a row's hop, or every seam of a final video. */
export function versionSeams(version: LongVideoVersion): { side: "head" | "tail" | "all"; state: SeamState }[] {
  const facts = version.seams && typeof version.seams === "object" ? version.seams as Record<string, unknown> : {};
  if (version.hop === null) return [{ side: "all", state: seamStatusFor(null, facts).status }];
  const state = (value: unknown): SeamState => value && typeof value === "object" &&
    CHECKED.has((value as { status?: string }).status ?? "") ? (value as { status: SeamState }).status : "unchecked";
  return (["head", "tail"] as const).flatMap((side) => facts[side] ? [{ side, state: state(facts[side]) }] : []);
}

/** What a board node's version history offers for one version: apply it, nothing new, or why it cannot. */
export function boardVersionAction(version: Pick<LongVideoVersion, "inFinal"> | null | undefined, current: boolean) {
  if (current) return "current" as const;
  return version?.inFinal ? "apply" as const : "blocked" as const;
}

/** A board's workflow follows its video model: Ref2VA with storyboard images and references, or text only. */
export type BoardWorkflow = "ref2va" | "t2va";
const WORKFLOW_PROFILES: Record<BoardWorkflow, string> = { ref2va: "h3-long-video", t2va: "h3-long-video-t2va" };

export function boardVideoModels<T extends Pick<ModelConfig, "kind" | "protocol" | "inputRules">>(
  models: readonly T[],
  workflow: BoardWorkflow,
): T[] {
  return models.filter((model) => model.kind === "video" && model.protocol === "h3_long_video" &&
    model.inputRules.profile === WORKFLOW_PROFILES[workflow]);
}

/** Full reference when clips are selected or its service is set up; text only when only that service is. */
export function defaultWorkflow(models: readonly Pick<ModelConfig, "kind" | "protocol" | "inputRules">[], hasReferences: boolean): BoardWorkflow {
  return !hasReferences && !boardVideoModels(models, "ref2va").length && boardVideoModels(models, "t2va").length ? "t2va" : "ref2va";
}

/** The canvases a board model renders, in the order the board command lists them. */
export function boardRatios(model: Pick<ModelConfig, "inputRules"> | undefined): (typeof RULE_FACTS.h3LongVideoRatios)[number][] {
  const allowed = model?.inputRules.aspectRatios;
  return RULE_FACTS.h3LongVideoRatios.filter((ratio) => !allowed || allowed.includes(ratio));
}
