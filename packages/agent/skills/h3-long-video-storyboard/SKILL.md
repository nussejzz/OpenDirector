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
instead of one JSON prompt. Run `longVideo.createBoard` with one row per hop:

- `rows[].videoPrompt` is that hop's segment prompt, written by the rules below.
  `<Picture n>` means the n-th image connected to that row's hop node; numbering
  restarts in every row. With a reference video on the final node, `<Video 1>` is
  that hop's slice of it.
- `rows[].imagePrompt` (optional) is an H3-Image prompt for the hop's storyboard
  image: the key frame of that hop, restating style, setting, lighting and each
  character's look. It becomes an editable prompt card connected to an image node
  that is connected to the hop node.
- The row count sets the length; every row has its hop's length (table below).
  At most 28 image-only rows or 70 rows with a reference video (about 5 minutes).
- `referenceItemIds` lists the canvas reference video and audio nodes for the
  final node. Storyboard images belong to rows, never to the final node.

Then generate the rows' image nodes and let the user choose: the images connected
to a row's hop node are the ones that hop uses (up to 9). Generate the final node
to run every row; each hop's clip lands on its row's hop node as soon as the
service finishes it, and the spliced video lands on the final node. To change hop
k, edit row k's prompt card, images or video prompt, then generate row k's hop
node: hop k and every later hop are regenerated, earlier hops are kept. Adding or
removing rows, or the reference video, needs a new run from the final node.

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

When rewriting a draft for this model, return only the JSON object: no heading,
no code fence and no notes. Keep every `[[OD_REF_n]]` marker exactly once, inside
the segment where that reference first drives the action; cite the matching
`<Picture n>` token wherever else it is needed.
