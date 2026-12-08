---
name: h3-long-video-storyboard
description: Write the prompt for the H3 long-video continuation model (ref2va-long, protocol h3_long_video) as the storyboard JSON the service plans its Ref2VA hops from, with one hop-aligned segment per hop. Use whenever a video node uses this model, including after prompt optimization; a plain-text prompt makes every hop repeat the same action.
---

# H3 long-video storyboard

The H3 long-video continuation model (`ref2va-long`) makes one video as a chain
of MiniMax-H3 Ref2VA hops. Each hop continues the previous hop's last frames and
receives exactly one prompt. The node prompt decides which prompt each hop gets:

- Plain text (or any JSON that is not a storyboard) is sent unchanged to **every
  hop**: every 10 seconds the same action restarts. Use it only when one
  instruction fits every moment, such as restyling a reference video.
- A **segments** storyboard gives each hop its own segment prompt. Use it for any
  story with beats, shots, dialogue or a change over time. With images only, this
  is the format to use.
- A timed **storyboard** (`type: storyboard`) exists only to restyle a reference
  video: the service writes every hop as "follow `<Video 1>` frame for frame" and
  reuses its soundtrack. It is rejected without a reference video.

## Long-video boards

When the user wants storyboard images per shot, wants to review the video hop by
hop, or will edit and regenerate single hops, lay the story out as a board
instead of one JSON prompt. Run `longVideo.createBoard` with `videoModelConfigId`
set to a `ref2va-long` configuration and one row per hop: this is the full
reference workflow, with H3-Image keyframes and an optional reference video and
audio. A `t2va-long` configuration makes a text-only board instead, whose rows
hold only their hop video nodes; follow h3-long-video-t2va-storyboard for it. The
row count sets the length and every row has its hop's length (table below): at
most 28 image-only rows, or 70 with a reference video (about 5 minutes).
`referenceItemIds` lists the canvas reference video and audio nodes for the final
node; pictures belong to rows, never to the final node. `seed` fixes the final
node's seed for every new run of the whole video; omit it for a new seed each
run.

### Pictures: one character sheet, chained keyframes

- `characterPrompt` is an H3-Image prompt for one character sheet of every
  recurring character and key prop, in the film's exact style, on a plain
  light-gray background: full-body front, side and back views on one ground line,
  front and side head close-ups, the props, the same lighting on every view, and
  no other text, scenery or people. Give one whenever a character appears in more
  than one row; without it every keyframe invents the character again.
- `rows[].imagePrompt` is the keyframe of the shot the hop opens on (the first
  row) or cuts to (later rows). It is an edit: Picture 1 is the sheet and
  Picture 2 is the previous row's keyframe. Write it as "Picture 1 is the
  character sheet and Picture 2 is the previous keyframe. Create the keyframe
  of ...", describing the composition, camera angle, framing, poses, expressions
  and props, then "Same style, setting, lighting and colors as Picture 2; the
  characters match Picture 1 exactly; no text." The first row has no previous
  keyframe, and without a sheet the previous keyframe is Picture 1.
- Give no `imagePrompt` to a row whose hop continues the previous shot without a
  cut: its keyframe would pull the hop away from the frames it continues.
- In a hop prompt, `<Picture 1>` is the sheet and `<Picture 2>` the row's
  keyframe; without a sheet the keyframe is `<Picture 1>`.

### Hop prompts

`rows[].videoPrompt` is one hop's MiniMax-H3 Ref2VA prompt with its six sections
in this order. Write every prompt on the board (sheet, keyframes and hops) in
English, whatever language the user writes in. Keep dialogue verbatim in its own
language inside `<d>[Chinese] ...</d>`. This replaces the companion skill's rule
to keep the draft's language. A hop prompt runs 2,000–4,000 characters, because
every hop restates everything it needs:

```text
subject_definitions:
<Subject 1> is the ... from the character sheet in <Picture 1>, with ... (full look and wardrobe).
<Subject 2> is the ... setting in <Picture 2>, with ... (layout, props, light).
<Picture 2> is the first-frame anchor of [Shot 1], defining the framing, poses and colors.

summary:
[keyframe completion + reference generation] One or two sentences on what this hop shows.

retention_analysis:
<Picture 2> ([Shot 1] first frame): fully_preserved - the first frame matches <Picture 2> in composition, pose and colors.
<Subject 1> (appears in [Shot 1]): fully_preserved - face, look and wardrobe follow <Picture 1>; the sheet's gray background, labels and multiple views are not carried into the video.

detailed_description:
One line on the film's look (style, palette, light), the same line in every hop.
[Shot 1] ... (framing, action with timings, camera movement with amplitude and speed, dialogue with speaker ids)
[Shot 2] At about 00:05.500, the shot cuts to ...
There are no subtitles or captions anywhere in the video, and the bottom of the frame stays clear of any text.

overall_soundscape:
The sounds the characters hear in this hop.

non_diegetic_music:
N/A
```

Continuity between hops:

- **The first hop** opens on its keyframe, as above.
- **Every later hop** starts with the last 22 frames (about 0.9 s) of the hop
  before it, pinned by the service. Its `[Shot 1]` continues the previous hop's
  last shot: the same framing, the same subjects in the same places and states,
  restated in full and written as "... continues". Never call the row's keyframe
  the first frame, and never write "continue <Picture 2>".
  - With a keyframe, the hop cuts to it at 00:01.500 or later:
    `[Shot 2] At about 00:01.500, the film cuts to the framing of <Picture 2>: ...`.
    Its retention line is `<Picture 2> ([Shot 2] first frame): fully_preserved - ...`
    and its summary tag is `[reference generation]`.
  - Without a keyframe, the shot runs on for the whole hop.
- Keep speaker ids, voices, wardrobe, props and their layout identical in every
  hop. Every hop's `non_diegetic_music` is `N/A`; score the film on the timeline,
  because music generated per hop breaks at every seam.

### Generating a board

Generate the sheet first, then the keyframes in row order, because each keyframe
edits from the one before it. A `pipeline.start` over a selection of the sheet
and keyframe nodes runs them in that order. Let the user review and choose: the
images connected to a row's hop node are the ones that hop uses (up to 9).
Generate the final node to run every row; each hop's clip lands on its row's hop
node as soon as the service finishes it, and the spliced video lands on the
final node. Do not run a row group, the board or a selection holding its video
nodes with `pipeline.start`: it is refused (`h3_long_video_pipeline`). Pipelines
are only for the sheet and keyframe image nodes.

To change hop k, edit row k's prompt card, keyframe or video prompt, then run
`generation.submit` on row k's hop node with `longVideoScope: "hop"`. Only hop k
is regenerated, locked to the end of hop k-1 and to the start of hop k+1, and
the final video is spliced again. Add `longVideoSeed: "keep"` to reuse the hop's
seed. Use `longVideoScope: "onward"` (the default) only when every later hop
should follow the change. Hop-only works on image-only boards; on the first row
it also needs service support and otherwise fails right away. `expectedVersions`
must carry the spec's `generation_spec` and the hop node's `canvas_item`
revisions; the CLI fills in only the spec, so pass
`--expected-version canvas_item:<hop node id>:<revision>`. A hop's length is
fixed. Its last second is the next hop's start, so its lines end about a second
before the hop does and its prompt ends in the state the next hop opens on. A
board node can apply only the version its final video uses. Adding or removing
rows, or the reference video, needs a new run from the final node.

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
1073741824) and `aspect_ratio` (`auto`, `16:9`, `9:16`, `1:1`, `4:3`, `3:4`,
`21:9`) replace the node's settings, so a pasted request reproduces itself. Omit
them to use the node's settings.

- The segment durations set the total length (5–300 seconds); the node's duration
  control is not used.
- The JSON must be valid: escape every line break inside a string as `\n` and
  every double quote as `\"`. Text that looks like a storyboard but does not
  parse is rejected, never sent as plain text.
- The service's timed-storyboard format for text-to-video jobs (top-level
  `subjects`, `music`, and scenes without `summary`) is a different service. Do
  not send it to this model; rewrite it as segments.

## Hop-aligned durations

The service hands each hop the segment that overlaps most of the hop's new
footage. Aligning each segment to one hop keeps every beat in its own hop and
makes the in-segment times exact.

| References | Hop 0 | Every later hop |
| --- | --- | --- |
| Images only | 277 frames = `11.541666666666666` s | 255 frames = `10.625` s |
| With a reference video | 124 frames = `5.166666666666667` s | 102 frames = `4.25` s |

- n image-only segments last `(277 + 255·(n − 1)) / 24` seconds: 1 = 11.5 s,
  3 = 32.8 s, 5 = 54.0 s, 6 = 64.7 s, 12 = 128.4 s. Pick the n closest to the
  wanted length; do not stretch or shrink a segment to hit a round number.
- An image-only job of 14.3 seconds or less is one request: use one segment of
  the wanted length. The service cannot run image-only lengths of about
  14.4–15.1 seconds, and they are rejected before submission.

## Writing each segment prompt

Each segment prompt is a complete MiniMax-H3 Ref2VA prompt. Follow the
h3-official-prompt-optimization structure for Ref2VA, and add these rules for
chained hops:

- **One hop, one window.** Describe only that segment's footage. Times are local
  to the segment: `00:00.000` is its start, and every event lies inside its
  duration.
- **Self-contained.** A hop sees only its own prompt, the references and the
  previous hop's last frames. Restate the style, setting, lighting, colour
  palette, each character's look and wardrobe, and the props and their layout in
  every segment, with the same wording each time.
- **Continue, then cut.** From the second segment on, `[Shot 1]` continues the
  previous segment's final shot and state ("... continues"). Its first 22 frames
  (about 0.9 s) are pinned from the previous hop, so put the first cut at
  `00:01.000` or later.
- **References.** Cite attached images as `<Picture 1>`, `<Picture 2>`, ... in
  the order they are attached, in every segment that uses them. Keep one role per
  image across all segments.
- **Pace.** Give each segment one or two legible beats. Do not repeat an action
  in a later segment unless the story repeats it.
- **Dialogue and sound.** Keep speaker ids (`(S1)`, `(S2)`) and voices identical
  across segments, put lines in `<d>[Chinese] ...</d>` (or the line's language),
  and write each segment's own soundscape.
- **No captions.** End the description with "There are no subtitles or captions
  anywhere in the video, and the bottom of the frame stays clear of any text."

## Length and drift

Long image-only chains drift: colour saturation drops a little at every hop
(measured about −17% at 60 s and −47% at 180 s) and the scene slowly loses
detail. Describing the lighting and colours of the reference images in every
segment helps. For a film longer than about one minute, make several video nodes
of up to about 60 seconds, each starting from the reference images, and join them
on the timeline.

## Prompt optimization output

When the generation settings include `longVideoRow`, the node is one hop of a
board. Return only that hop's prompt as plain text, in the six sections above
and in English, never as JSON. When `continues` is true, open `[Shot 1]` by
continuing the final shot of `previousPrompt`.

Otherwise the node is a whole long video:

When rewriting a draft for this model, return only the JSON object: no heading,
no code fence and no notes. Keep every `[[OD_REF_n]]` marker exactly once, inside
the segment where that reference first drives the action; cite the matching
`<Picture n>` token wherever else it is needed.
