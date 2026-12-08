import assert from "node:assert/strict";
import test from "node:test";
import type { CanvasItem, Job, ProjectSnapshot, ResultVersion } from "../src/contracts/generated.ts";
import { createDocument, createNode, type CanvasDocument, type CanvasNode } from "../src/canvas/model.ts";
import { copySelection, pasteFragment } from "../src/canvas/operations.ts";
import { copyGenerationSettings, isGenerationSettings, sameGenerationSettings } from "../src/canvas/dataBoundary.ts";
import { generationDefaults } from "../src/canvas/generationCatalog.ts";
import {
  boardMemberOf,
  boardRowLimit,
  boardRowOf,
  boardSeconds,
  boardVersionAction,
  containsBoardVideo,
  hopNotes,
  hopScopes,
  boardRatios,
  boardVideoModels,
  defaultWorkflow,
  longVideoMarker,
  parseSeed,
  runOptions,
  seamBadges,
  seamStatusFor,
  versionSeams,
} from "../src/canvas/longVideoBoard.ts";

function generation(node: CanvasNode) {
  node.data.settings = { model: "ref2va-long", mode: "video", prompt: "" } as CanvasNode["data"]["settings"];
  return node;
}

function board(rows: number) {
  const document: CanvasDocument = createDocument("board");
  const group = { ...createNode("group"), longVideo: { role: "board" as const } };
  const final = { ...generation(createNode("video")), parentId: group.id };
  const hops = Array.from({ length: rows }, (_, hop) => {
    const row = { ...createNode("group"), parentId: group.id, longVideo: { role: "row" as const, hop } };
    const image = { ...createNode("image"), parentId: row.id };
    const video = { ...generation(createNode("video")), parentId: row.id };
    return { row, image, video };
  });
  document.nodes = [group, final, ...hops.flatMap(({ row, image, video }) => [row, image, video])];
  return { document, group, final, hops };
}

const seam = (hop: number, status: string) => ({ hop, status, overlapOk: true, videoIdentical: true });

test("a board marker survives only as a board or a numbered row", () => {
  assert.deepEqual(longVideoMarker({ role: "board" }), { role: "board" });
  assert.deepEqual(longVideoMarker({ role: "board", hop: null }), { role: "board" });
  assert.deepEqual(longVideoMarker({ role: "row", hop: 2 }), { role: "row", hop: 2 });
  for (const value of [{ role: "row" }, { role: "row", hop: -1 }, { role: "row", hop: 1.5 }, { role: "board", hop: 1 }, "row", null])
    assert.equal(longVideoMarker(value), undefined);
});

test("a hop node knows its row, the board's final node and whether the board has a reference video", () => {
  const { document, group, final, hops } = board(3);
  assert.deepEqual(boardRowOf(document, hops[1]!.video.id), {
    hop: 1, rows: 3, boardId: group.id, finalId: final.id, hasVideo: false,
  });
  assert.equal(boardRowOf(document, final.id), null);
  assert.equal(boardRowOf(document, hops[1]!.image.id), null);
  assert.deepEqual(boardMemberOf(document, final.id), { boardId: group.id, finalId: final.id, hop: null, rows: 3 });
  const clip = createNode("video", { x: 0, y: 0 }, { src: "/clip.mp4" });
  const audio = createNode("audio", { x: 0, y: 0 }, { src: "/voice.wav" });
  document.nodes.push(audio);
  document.edges = [{ id: "voice", source: audio.id, target: final.id }];
  assert.equal(boardRowOf(document, hops[2]!.video.id)?.hasVideo, false);
  document.nodes.push(clip);
  document.edges.push({ id: "clip", source: clip.id, target: final.id });
  assert.equal(boardRowOf(document, hops[2]!.video.id)?.hasVideo, true);
  const loose = generation(createNode("video"));
  document.nodes.push(loose);
  assert.equal(boardRowOf(document, loose.id), null);
  assert.equal(boardMemberOf(document, loose.id), null);
});

test("a final node's video references count pinned clips and subjects as the board run does", () => {
  const { document, final, hops } = board(2);
  const specId = crypto.randomUUID(), clipId = crypto.randomUUID(), subjectId = crypto.randomUUID(), sheetId = crypto.randomUUID();
  const asset = (kind: string) => ({ assetId: crypto.randomUUID(), revision: 1, fingerprint: "f", kind });
  const reference = (extra: object) => ({ id: crypto.randomUUID(), targetSpecId: specId, active: true, ...extra });
  const snapshot = (references: object[]) => ({
    canvasItems: [
      { id: final.id, kind: "video", binding: { role: "generation", objectRef: { id: specId } } },
      { id: clipId, kind: "video", binding: { role: "material", objectRef: asset("video") } },
      { id: subjectId, kind: "subject", binding: { role: "editor", objectRef: { id: sheetId } } },
    ],
    editorDocuments: [{ id: sheetId, kind: "subject", data: { main: asset("image"), auxiliaries: [asset("video")], voice: null } }],
    references,
  }) as unknown as ProjectSnapshot;
  const hasVideo = (references: object[]) => boardRowOf(document, hops[1]!.video.id, snapshot(references))?.hasVideo;
  assert.equal(hasVideo([]), false);
  assert.equal(hasVideo([reference({ binding: "pinned", source: asset("video") })]), true);
  assert.equal(hasVideo([reference({ binding: "pinned", source: asset("video"), active: false })]), false);
  assert.equal(hasVideo([reference({ binding: "pinned", source: asset("video"), targetSpecId: crypto.randomUUID() })]), false);
  assert.equal(hasVideo([reference({ binding: "pinned", source: asset("audio") })]), false);
  assert.equal(hasVideo([reference({ binding: "follow_current", source: { objectType: "canvas_item", id: clipId } })]), true);
  assert.equal(hasVideo([reference({ binding: "follow_current", source: { objectType: "canvas_item", id: subjectId } })]), true);
  const clip = createNode("video", { x: 0, y: 0 }, { src: "/clip.mp4" });
  document.nodes.push(clip);
  document.edges = [{ id: "clip", source: clip.id, target: final.id }];
  assert.equal(boardRowOf(document, hops[1]!.video.id, { canvasItems: [], editorDocuments: [], references: [] } as unknown as ProjectSnapshot)?.hasVideo, true);
});

test("a row offers this hop only by default except on the first row, a one-row board and a board with a reference video", () => {
  assert.deepEqual(hopScopes({ hop: 0, rows: 3, hasVideo: false }), { primary: "onward", hop: "first" });
  assert.deepEqual(hopScopes({ hop: 1, rows: 3, hasVideo: false }), { primary: "hop", hop: "enabled" });
  assert.deepEqual(hopScopes({ hop: 2, rows: 3, hasVideo: false }), { primary: "hop", hop: "enabled" });
  assert.deepEqual(hopScopes({ hop: 0, rows: 1, hasVideo: false }), { primary: "onward", hop: "enabled" });
  assert.deepEqual(hopScopes({ hop: 1, rows: 3, hasVideo: true }), { primary: "onward", hop: "disabled" });
  assert.deepEqual(hopScopes({ hop: 0, rows: 1, hasVideo: true }), { primary: "onward", hop: "disabled" });
});

test("a row's hints say what this hop only keeps and whether the end joins a next hop", () => {
  assert.deepEqual(hopNotes({ hop: 0, rows: 3, hasVideo: false }), { hint: "generation.longVideo.hopHint", joinsNext: true });
  assert.deepEqual(hopNotes({ hop: 1, rows: 3, hasVideo: false }), { hint: "generation.longVideo.hopHint", joinsNext: true });
  assert.deepEqual(hopNotes({ hop: 2, rows: 3, hasVideo: false }), { hint: "generation.longVideo.hopHintLast", joinsNext: false });
  assert.deepEqual(hopNotes({ hop: 0, rows: 1, hasVideo: false }), { hint: "generation.longVideo.hopHintSingle", joinsNext: false });
  assert.deepEqual(hopNotes({ hop: 1, rows: 3, hasVideo: true }), { hint: "generation.longVideo.hopDisabledVideo", joinsNext: true });
});

test("a row's scope submits its regeneration scope, and the seed choice only with this hop only", () => {
  assert.deepEqual(runOptions("hop", false), { longVideoScope: "hop", longVideoSeed: "new" });
  assert.deepEqual(runOptions("hop", true), { longVideoScope: "hop", longVideoSeed: "keep" });
  assert.deepEqual(runOptions("onward", true), { longVideoScope: "onward" });
  assert.deepEqual(runOptions(hopScopes({ hop: 1, rows: 3, hasVideo: false }).primary, false),
    { longVideoScope: "hop", longVideoSeed: "new" });
  assert.deepEqual(runOptions(hopScopes({ hop: 0, rows: 3, hasVideo: false }).primary, true), { longVideoScope: "onward" });
});

test("a pipeline is not offered on a group that holds a board's video nodes", () => {
  const { document, group, final, hops } = board(2);
  const wrapper = createNode("group");
  group.parentId = wrapper.id;
  const plain = createNode("group");
  const image = { ...createNode("image"), parentId: plain.id };
  const loose = { ...generation(createNode("video")), parentId: plain.id };
  const empty = { ...createNode("group"), longVideo: { role: "board" as const } };
  document.nodes.unshift(wrapper);
  document.nodes.push(plain, image, loose, empty);
  for (const id of [wrapper.id, group.id, hops[0]!.row.id, hops[1]!.row.id, empty.id])
    assert.equal(containsBoardVideo(document, id), true, id);
  assert.equal(containsBoardVideo(document, plain.id), false);
  assert.equal(Boolean(boardMemberOf(document, final.id)), true);
});

test("a row copied without its board is a plain group; a copied board keeps its rows", () => {
  const { document, group, hops } = board(3);
  const row = pasteFragment(document, copySelection(document, [hops[1]!.row.id]), { x: 40, y: 40 }, "duplicate");
  const copy = row.document.nodes.find((node) => row.ids.includes(node.id) && node.type === "group")!;
  const copiedHop = row.document.nodes.find((node) => node.parentId === copy.id && node.type === "video")!;
  assert.equal(copy.parentId, undefined);
  assert.equal(copy.longVideo, undefined);
  assert.equal(boardMemberOf(row.document, copiedHop.id), null);
  assert.deepEqual(boardRowOf(row.document, hops[1]!.video.id)?.rows, 3);
  const whole = pasteFragment(document, copySelection(document, [group.id]), { x: 40, y: 40 }, "duplicate");
  const copied = whole.document.nodes.filter((node) => whole.ids.includes(node.id));
  const markers = copied.flatMap((node) => node.longVideo ? [node.longVideo] : []).sort((a, b) => (a.hop ?? -1) - (b.hop ?? -1));
  assert.deepEqual(markers, [{ role: "board" }, { role: "row", hop: 0 }, { role: "row", hop: 1 }, { role: "row", hop: 2 }]);
  const copiedRow = copied.find((node) => node.longVideo?.role === "row" && node.longVideo.hop === 2)!;
  const hop = copied.find((node) => node.parentId === copiedRow.id && node.type === "video")!;
  assert.deepEqual(boardRowOf(whole.document, hop.id)?.hop, 2);
});

test("board length and row limit follow the shared hop frames", () => {
  assert.equal(boardSeconds(3, false).toFixed(2), "32.79");
  assert.equal(boardSeconds(1, true).toFixed(4), "5.1667");
  assert.equal(boardRowLimit(false), 28);
  assert.equal(boardRowLimit(true), 70);
});

test("a row's seam badge is the worse of its head and tail seams in the final video", () => {
  const facts = { revision: 4, seams: [seam(1, "match"), seam(2, "review")] };
  assert.deepEqual(seamStatusFor({ hop: 0, rows: 3 }, facts), { revision: 4, status: "match", head: null, tail: "match" });
  assert.deepEqual(seamStatusFor({ hop: 1, rows: 3 }, facts), { revision: 4, status: "review", head: "match", tail: "review" });
  assert.deepEqual(seamStatusFor({ hop: 2, rows: 3 }, facts), { revision: 4, status: "review", head: "review", tail: null });
  const differ = { revision: 5, seams: [seam(1, "mismatch"), seam(2, "review")] };
  assert.equal(seamStatusFor({ hop: 1, rows: 3 }, differ).status, "mismatch");
  assert.equal(seamStatusFor(null, differ).status, "mismatch");
  assert.equal(seamStatusFor(null, facts).status, "review");
  assert.equal(seamStatusFor(null, { revision: 1, seams: [seam(1, "match"), seam(2, "match")] }).status, "match");
  assert.deepEqual(seamStatusFor({ hop: 1, rows: 3 }, undefined), { status: "unchecked", head: "unchecked", tail: "unchecked" });
  assert.deepEqual(seamStatusFor({ hop: 1, rows: 3 }, { revision: 2, seams: null }),
    { revision: 2, status: "unchecked", head: "unchecked", tail: "unchecked" });
  assert.equal(seamStatusFor({ hop: 1, rows: 3 }, { revision: 2, seams: [seam(1, "match")] }).status, "unchecked");
  assert.equal(seamStatusFor({ hop: 1, rows: 3 }, { revision: 2, seams: [seam(1, "mismatch")] }).status, "mismatch");
  assert.equal(seamStatusFor(null, { revision: 1 }).status, "unchecked");
});

test("a version names its run and the seams it recorded", () => {
  const row = { revision: 3, scope: "hop" as const, hop: 1, inFinal: true };
  assert.deepEqual(versionSeams({ ...row, seams: { head: seam(1, "match"), tail: seam(2, "review") } }),
    [{ side: "head", state: "match" }, { side: "tail", state: "review" }]);
  assert.deepEqual(versionSeams({ ...row, hop: 0, seams: { head: null, tail: seam(1, "match") } }),
    [{ side: "tail", state: "match" }]);
  assert.deepEqual(versionSeams({ ...row, seams: { revision: 3, try: 2 } }), []);
  assert.deepEqual(versionSeams({ ...row, seams: null }), []);
  assert.deepEqual(versionSeams({ ...row, hop: null, seams: { seams: [seam(1, "match"), seam(2, "mismatch")] } }),
    [{ side: "all", state: "mismatch" }]);
});

test("a board node applies only a version the final video uses that the node does not show yet", () => {
  assert.equal(boardVersionAction({ inFinal: true }, false), "apply");
  assert.equal(boardVersionAction({ inFinal: false }, false), "blocked");
  assert.equal(boardVersionAction(null, false), "blocked");
  assert.equal(boardVersionAction({ inFinal: true }, true), "current");
  assert.equal(boardVersionAction({ inFinal: false }, true), "current");
});

test("seam badges follow the result the final node shows", () => {
  const projectId = crypto.randomUUID();
  const ids = Array.from({ length: 20 }, () => crypto.randomUUID());
  const item = (id: string, kind: string, extra: object) => ({
    id, projectId, kind, title: kind, visible: true, position: { x: 0, y: 0 }, width: 1, height: 1, zIndex: 0,
    locked: false, revision: 1, parentId: null, ...extra,
  }) as unknown as CanvasItem;
  const [boardId, finalId, finalSpec, row0, row1, hop0, hop1, spec0, spec1, asset, resultId, jobId] = ids;
  const base = {
    canvasItems: [
      item(boardId!, "group", { longVideo: { role: "board" }, binding: { role: "container" } }),
      item(finalId!, "video", { parentId: boardId, binding: { role: "generation", objectRef: { id: finalSpec } } }),
      item(row0!, "group", { parentId: boardId, longVideo: { role: "row", hop: 0 }, binding: { role: "container" } }),
      item(row1!, "group", { parentId: boardId, longVideo: { role: "row", hop: 1 }, binding: { role: "container" } }),
      item(hop0!, "video", { parentId: row0, binding: { role: "generation", objectRef: { id: spec0 } } }),
      item(hop1!, "video", { parentId: row1, binding: { role: "generation", objectRef: { id: spec1 } } }),
    ],
    generationSpecs: [{ id: finalSpec, currentResultId: null }, { id: spec0 }, { id: spec1 }],
    results: [],
    jobs: [],
  };
  assert.equal(seamBadges(base as unknown as ProjectSnapshot).size, 0);
  const snapshot = {
    ...base,
    generationSpecs: [{ id: finalSpec, currentResultId: resultId }, { id: spec0 }, { id: spec1 }],
    results: [{ id: resultId, jobId, specId: finalSpec, asset: { assetId: asset } }] as unknown as ResultVersion[],
    jobs: [{
      id: jobId, technicalCheck: { status: "passed", message: "", facts: { h3LongVideo: { revision: 2, seams: [seam(1, "review")] } } },
    }] as unknown as Job[],
  } as unknown as ProjectSnapshot;
  const badges = seamBadges(snapshot);
  assert.deepEqual(badges.get(finalId!), { revision: 2, status: "review" });
  assert.deepEqual(badges.get(hop0!), { revision: 2, status: "review", head: null, tail: "review" });
  assert.deepEqual(badges.get(hop1!), { revision: 2, status: "review", head: "review", tail: null });
});

test("a board's workflow follows the long-video models that are set up", () => {
  const model = (profile: string, aspectRatios?: string[]) => ({ kind: "video" as const, protocol: "h3_long_video" as const,
    inputRules: { profile, allowedKinds: ["text"], maxImages: 0, maxVideos: 0, maxAudios: 0, videoModes: ["reference" as const],
      aspectRatios } });
  const ref2va = model("h3-long-video", ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]);
  const t2va = model("h3-long-video-t2va", ["16:9", "9:16", "1:1"]);
  const image = { ...model("h3-long-video"), kind: "image" as const };
  assert.deepEqual(boardVideoModels([ref2va, t2va, image], "ref2va"), [ref2va]);
  assert.deepEqual(boardVideoModels([ref2va, t2va, image], "t2va"), [t2va]);
  assert.equal(defaultWorkflow([ref2va, t2va], false), "ref2va");
  assert.equal(defaultWorkflow([t2va], false), "t2va");
  // Selected clips only make sense for the full-reference workflow.
  assert.equal(defaultWorkflow([t2va], true), "ref2va");
  assert.equal(defaultWorkflow([], false), "ref2va");
  assert.deepEqual(boardRatios(t2va), ["16:9", "9:16", "1:1"]);
  assert.deepEqual(boardRatios(ref2va), ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]);
  assert.deepEqual(boardRatios(undefined), ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]);
});

test("a typed seed is a whole number below the service limit or empty", () => {
  assert.equal(parseSeed(""), undefined);
  assert.equal(parseSeed("  "), undefined);
  assert.equal(parseSeed(" 11602951 "), 11602951);
  assert.equal(parseSeed("0"), 0);
  assert.equal(parseSeed("1073741823"), 1073741823);
  for (const text of ["1073741824", "-1", "3.5", "1e3", "abc"]) assert.equal(parseSeed(text), null, text);
});

test("a node's fixed seed survives copying and is detected for saving", () => {
  const settings = { ...generationDefaults("video"), seed: 11602951 };
  const copy = copyGenerationSettings(settings);
  assert.equal(copy.seed, 11602951);
  assert.equal(isGenerationSettings(copy), true);
  assert.equal(sameGenerationSettings(copy, { ...copy, seed: 42 }), false);
  assert.equal(sameGenerationSettings(copy, { ...copy, seed: undefined }), false);
  for (const seed of [-1, 1.5, Number.NaN]) assert.equal(isGenerationSettings({ ...copy, seed }), false, String(seed));
});
