---
name: h3-long-video-t2va-storyboard
description: Write prompts and boards for the text-only H3 long-video model (t2va-long, protocol h3_long_video), which chains MiniMax-H3 text-to-video hops with no reference images, video or audio. Use whenever a video node uses this model, including after prompt optimization; a plain-text prompt makes every hop repeat the same action.
---

# H3 text-only long-video storyboard

The text-only H3 long-video model (`t2va-long`) makes one video as a chain of
MiniMax-H3 text-to-video hops. Each hop continues the last 22 frames (about
0.9 s) of the hop before it and receives exactly one prompt. Nothing else
reaches the model: no pictures, reference video or audio, so `<Picture n>`,
`<Video n>` and `<Audio n>` never appear. A connected text node is appended to
the prompt as plain text.

The node prompt decides which prompt each hop gets:

- Plain text is sent unchanged to **every hop**: every 10 seconds the same
  action restarts. Use it only for one instruction that fits every moment.
- A **segments** storyboard gives each hop its own segment prompt. Use it for
  any story with beats, shots, dialogue or a change over time.
- A timed storyboard (`type: storyboard`) is not available for this model.

The full-reference model `ref2va-long` is a separate service with its own skill,
h3-long-video-storyboard.

## Lengths, canvas and seed

| Hop | Frames | Seconds |
| --- | --- | --- |
| Hop 0 | 277 | `11.541666666666666` |
| Every later hop | 255 | `10.625` |

- n segments last `(277 + 255·(n − 1)) / 24` seconds: 1 = 11.5 s, 3 = 32.8 s,
  6 = 64.7 s, 12 = 128.4 s. Pick the n closest to the wanted length; do not
  stretch or shrink a segment to hit a round number.
- A job of up to 362 frames (about 15 s) is one request without a seam. A
  longer one is the 277-frame hop followed by 255-frame hops, and the service
  trims the result to the requested length. The total is 5–300 seconds.
- The canvas is 16:9, 9:16 or 1:1. Automatic means 16:9.
- Hop k uses `seed + 10007·k`. A seed fixed on the node (or a board's final
  node) makes every new run start from it; without one each run draws a new
  seed.

## Output format

The node prompt is one JSON object, in either form:

```json
{"type": "segments",
 "opening": "Optional: one sentence describing the very first frame",
 "segments": [{"duration": 11.541666666666666, "prompt": "..."},
              {"duration": 10.625, "prompt": "..."}]}
```

```json
{"storyboard": {"type": "segments", "segments": [{"duration": 11.541666666666666, "prompt": "..."}]},
 "duration": 0, "seed": 3, "aspect_ratio": "16:9", "opening": ""}
```

The second form is the service's own request. Its `seed` (an integer below
1073741824) and `aspect_ratio` (`16:9`, `9:16` or `1:1`) replace the node's
settings, so a pasted request reproduces itself.

- The segment durations set the total length; the node's duration control is
  not used.
- The JSON must be valid: escape every line break inside a string as `\n` and
  every double quote as `\"`.

## Writing each segment prompt

Each segment prompt is a complete MiniMax-H3 text-to-video prompt in the
h3-official-prompt-optimization structure: no instruction line, then
`integrated_multimodal_description:`, `overall_soundscape:` and
`non_diegetic_music:`, separated by blank lines. Write every prompt in English,
whatever language the user writes in, and keep dialogue verbatim in its own
language inside `<d>[Chinese] ...</d>`. This replaces the companion skill's rule
to keep the draft's language.

```text
integrated_multimodal_description: [Shot 1] Live-action, cinematic, ... (the film's look, the same words in every hop), a static medium-wide shot of ... (setting, layout, light) ... continues: ... (every visible character's full look and wardrobe, pose and action with timings). [Shot 2] At 00:01.500, the shot cuts to ... The camera holds each shot steady. There are no subtitles or captions anywhere in the video, and the bottom of the frame stays clear of any text.

overall_soundscape: The sounds the characters hear in this hop.

non_diegetic_music: N/A
```

- **The text is the only memory.** A hop sees its own prompt and the previous
  hop's last 22 frames, nothing else. Restate the style, setting, lighting,
  colour palette, each character's face, hair, wardrobe and accessories, and
  every prop and its place, in every segment with the same wording. Anything the
  text leaves out (a glasses frame colour, a hat's shape) drifts from hop to hop,
  and a character absent from the last 22 frames comes back only as the text
  describes them.
- **One hop, one window.** Times are local to the segment: `00:00.000` is its
  start, and every event lies inside its duration. Give each segment one or two
  legible beats, and do not repeat an action unless the story repeats it.
- **Continue, then cut.** From the second segment on, `[Shot 1]` continues the
  previous segment's final shot and state, restated in full and written as
  "... continues". Its first 22 frames are pinned from the previous hop, so put
  the first cut at `00:01.500` or later.
- **End where the next hop starts.** The last second of a hop is the opening of
  the next one: finish each line about a second before the segment ends, and end
  the segment in the state the next segment opens on.
- **Dialogue and sound.** Keep speaker ids (`(S1)`, `(S2)`) and voices identical
  across segments and write each segment's own soundscape. Every
  `non_diegetic_music` is `N/A`; score the film on the timeline, because music
  generated per hop breaks at every seam.
- **No captions.** End the description with "There are no subtitles or captions
  anywhere in the video, and the bottom of the frame stays clear of any text."
  Burned-in subtitles can still appear on a hop with dialogue; regenerate that
  hop.
- **Hands and gaze.** An animal that has to pick up or squeeze a tool often gets
  human hands. Pre-place tools, have it work "alone, with only its own paws",
  and prefer tipping or pushing with both paws. A person "side-on in profile,
  facing" someone talks to them rather than to the camera.

## Text-only long-video boards

To review the video hop by hop or edit single hops, lay the story out as a board
instead of one JSON prompt: run `longVideo.createBoard` with
`videoModelConfigId` set to a `t2va-long` configuration and one row per hop. The
model makes it a text-only board:

- Each row holds only its hop video node; `rows[].videoPrompt` is that hop's
  prompt in the structure above, as plain text, never JSON.
- Give no `imagePrompt`, `characterPrompt` or `referenceItemIds`: they belong to
  `ref2va-long` boards and are rejected here. `imageModelConfigId` is not used.
- `aspectRatio` is `16:9`, `9:16` or `1:1`. Set `seed` to fix the final node's
  seed; omit it for a new seed on every run.
- A board has at most 28 rows (about 5 minutes) and every row has its hop's
  length from the table above.

Generate the final node to run every row; each hop's clip lands on its row's hop
node as soon as the service finishes it, and the spliced video lands on the
final node. To change hop k, edit row k's video prompt, then run
`generation.submit` on row k's hop node with `longVideoScope: "hop"`: only hop k
is regenerated, locked to the end of hop k-1 and to the start of hop k+1, and
the final video is spliced again. Add `longVideoSeed: "keep"` to reuse the hop's
seed. Use `longVideoScope: "onward"` (the default) when every later hop should
follow the change. The first row and a one-row board default to onward; hop-only
on the first row needs service support and otherwise fails right away.
`expectedVersions` must carry the spec's `generation_spec` and the hop node's
`canvas_item` revisions; the CLI fills in only the spec, so pass
`--expected-version canvas_item:<hop node id>:<revision>`. A board node can
apply only the version its final video uses. Adding or removing rows needs a new
run from the final node. Do not run a row group, the board or a selection
holding its video nodes with `pipeline.start`: it is refused
(`h3_long_video_pipeline`).

## Prompt optimization output

When the generation settings include `longVideoRow`, the node is one hop of a
board. Return only that hop's prompt as plain text, in the structure above and
in English, never as JSON. When `continues` is true, open `[Shot 1]` by
continuing the final shot of `previousPrompt`.

Otherwise the node is a whole long video: return only the segments JSON object,
with no heading, code fence or notes. Keep every `[[OD_REF_n]]` marker exactly
once, inside the segment where that text reference first matters.
