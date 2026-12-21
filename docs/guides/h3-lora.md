# H3 LoRA and sampling on a vLLM-Omni connection

[中文](h3-lora.zh-CN.md)

A self-hosted [vLLM-Omni](https://github.com/vllm-project/vllm-omni) MiniMax-H3 or FastH3 video connection can declare the weights its server runs: LoRA adapters such as Pika Flex Turbo, LightX2V Turbo, FlashGen or PAI Acc, and the step count, flow shifts and sampler those adapters require. Every job of that connection sends them: generation nodes and the H3 video tools (Motion poster, Partial reshoot, Video edit, Subtitle erasure). The server stays the authority: it checks each request against the adapter it loaded and rejects a mismatch, and OpenDirector does not re-validate adapter files.

## The declaration

`videoWeights` is an optional field of a video model configuration. Omitted fields send nothing.

| Field | Values | Sent as |
| --- | --- | --- |
| `partition` | `fl2va`, `ref2va`, `combined` | Nothing; the server's `--task-type` |
| `tasks` | subset of `t2va`, `fl2va`, `ref2va` | Nothing; the tasks the active weights serve |
| `delivery` | `request` (default), `server_merged` | `server_merged` sends no `lora` |
| `lora` | one `{name, path, scale}`; `path` is a file on the server, `scale` 0–10 (default 1) | `lora` |
| `numInferenceSteps` | 1–1000 | `num_inference_steps` |
| `flowShift` | above 0 | `flow_shift` |
| `audioFlowShift` | above 0 | `extra_params.audio_flow_shift` |
| `sampler` | `euler`, `res_multistep`, `heun`, `dpmpp_2m` | `extra_params.sampler` |

The adapter is sent as the object `{"name", "path", "scale"}` used by the vLLM-Omni recipe. A declaration holds one adapter: vLLM-Omni documents an array form for several adapters, which OpenDirector has not yet run on a GPU server, so stacking adapters is not offered.

A connection without `videoWeights` sends exactly the requests it sent before this field existed. Base H3 needs no declaration, and OpenDirector does not add `num_inference_steps=50` to its requests. The vLLM-Omni MiniMax-H3 recipe calls the server default a 50-point schedule, and the vLLM-Omni LoRA guide counts `num_inference_steps` as denoising updates (an N-point schedule is N−1 updates), so an explicit 50 may not reproduce the default; this has not been measured.

FastH3 runs a fixed schedule (8 steps, guidance 1, audio shift 3; 20 steps for first/last frames). A FastH3 connection may declare an ordinary `lora` adapter only; every other field (steps, shifts, sampler, delivery, partition, tasks) is refused when the connection is saved, and a generation or a FastH3 video tool task is refused with the same code if the saved declaration was edited by hand.

To compare weight sets on one request, fix the node's `seed` (see [video model capabilities](video-model-capabilities.md)); FastH3 keeps drawing a seed per job.

## In model settings

Open Settings, Model connections, Video model, and manage a vLLM-Omni service. Expand a model's details and "References and output", then "H3 weights (LoRA and sampling)". The section appears for MiniMax-H3 and FastH3 models; FastH3 shows the adapter only, and switching a model to FastH3 keeps only its adapter and drops the errors of the fields it hides.

1. Add an adapter: its name and the file path on the server. A connection holds one adapter.
2. The section names the preset the filename matches. "Fill from file name" reads the preset for the path as typed and fills the partition, tasks, steps, shifts, sampler and scale it publishes; every field stays editable. Tasks outside the chosen partition cannot be ticked. Steps are whole numbers up to 1000, shifts above 0 and at most 100, and scales 0–10.
3. Rules the server applies to these weights are listed under the fields. They are explanations only: OpenDirector saves what you enter and the server decides.
4. Save the service. The canvas model picker shows the model as `MiniMax-H3 · <adapter name> · <n> steps`.

| Preset | Recognised file | Fills | Rules shown |
| --- | --- | --- | --- |
| Pika Flex Turbo | `pika_h3_flex_turbo_<n>step[_draft\|_hd]_<fl2va\|ref2va>[_lite_rK].safetensors` | partition of the file, `n` steps, flow shift 6 (FL2VA) or 12 (Ref2VA), audio shift 3 | needs a dedicated `--task-type` matching the file; full files raise the LoRA buffer rank to 768 |
| LightX2V Turbo | the nine published `minimax_h3_<fl2v\|ref2v>_turbo_…` files | steps; flow shift 6 for `_768p` files except `8step_v1.2` (12), 12 for the others; audio shift 3; `fl2v` tasks `t2va`, `fl2va` (`ref2va` for `8step_v1.2` on a Ref2VA server); `ref2v` partition and task `ref2va` | path must be the `--lora-path` file; scale multiplies the artifact's alpha; `ref2v` needs `--task-type ref2va`; a Ref2VA server refuses other `fl2v` files; ComfyUI exports are refused |
| FlashGen | `minimax_h3_t2va_flashgen_4step_v1.0_768p_bf16.safetensors` (T2VA v1); other files named `flashgen` are recognised as FlashGen only | v1: 4 steps, task `t2va`, partition `fl2va` when undeclared; other files: nothing, because the v2 filenames are not published | runtime application only and no stacking; enter a v2 export's scale 1.0, flow shift 12 and audio shift 3 yourself; step execution needs the step count |
| PAI Acc | `MiniMax-H3-<FL2VA\|Ref2VA>-Acc-8Step.safetensors` | partition of the file, 8 steps, flow shift 12, audio shift 3, `euler`, scale 1.0 | refused on a combined server, with step execution, merged application or `tea_cache`; keep the filename |
| Server-fixed schedule | no adapter, a step count | nothing | the server may refuse any `lora` field |
| Custom | any other file | nothing | the server may validate the adapter by its metadata |

`POST /api/model-configs/h3-weights` returns the same preset, prefill and warning codes for a draft connection; it reads nothing from the server and saves nothing.

## Accepted jobs keep their weights

Accepting a job freezes the declaration and its identity into the job's provider parameters (`h3Weights`). The identity covers the fields the requests carry: `delivery` with the adapter, steps, shifts and sampler. `partition` and `tasks` send nothing and do not change it, so a declaration of only those keeps the identity of an undeclared connection. The request is built from the frozen copy, so editing the connection later does not change a queued or running job. Recovering a job and auto-adopting its result both compare the frozen identity with the connection's current one: after a change, recovery stops the job for review and a finished result stays a candidate instead of replacing the current result. Dispatching or recovering an accepted job checks its mode against the declaration frozen with it, so declaring only `partition` or `tasks` later does not stop it, even when the new declaration no longer offers its mode. An accepted tool task keeps the connection it was accepted with and compares the same identity: declaring only `partition` or `tasks` does not stop it, even when the new declaration no longer serves its task; if the weights change before it runs, the task stops and asks for a new attempt, and a remote call it already made is not queried or cancelled through the changed connection.

## Several weight sets on one server

Each weight set is its own model configuration. To use base H3 and an adapter on the same server, add the same address and model ID as two separate services and declare weights on one of them. On a Ref2VA vLLM-Omni server started with one Pika 4-step file (`--lora-backend peft`, request execution), base and Pika jobs sent alternately through two such connections (base, Pika, base, Pika, one seed) gave byte-identical base outputs and byte-identical Pika outputs, so a request without `lora` ran the base weights after a Pika request. Other servers, backends and adapters have not been measured.

## Server prerequisites

- Start the server with `--lora-backend peft` (the default) and runtime application. `--lora-application merged` rejects per-request adapters; declare `delivery: server_merged` for such a server.
- Start it with the `--task-type` you declare as `partition`. Pika Flex Turbo files and the dedicated LightX2V `ref2v` files need a dedicated `--task-type ref2va` or `fl2va` server matching the file.
- Send the adapter's own contract. Pika `pika_h3_flex_turbo_<n>step…` files take `n` steps, flow shift 6 (FL2VA files) or 12 (Ref2VA files) and audio shift 3. The server's flow shift default is 12, so a shift-6 file must declare 6.
- LightX2V Turbo: `path` must be the file the server preloaded with `--lora-path`; keep the published filename.
- A server started with `--step-execution` needs an explicit `numInferenceSteps` for adapters that carry their own schedule.

## Modes, continuation and reuse follow the weights

The declared `partition` and `tasks` decide which modes a native H3 connection offers. An FL2VA server serves `t2va` and `fl2va`, a Ref2VA server serves `ref2va`, and a combined server or an undeclared partition serves all three; `tasks` can only narrow that set, and a save that lists a task outside the partition is refused with `h3_weights_task_partition`. First-frame mode is offered for `t2va` (no image) or `fl2va` (one first frame), reference mode for `ref2va`, and continuation for `t2va` (text only) or `ref2va` (with images, audio or reference videos). A submission whose actual task falls outside the set is refused with `h3_weights_task_unsupported`. The H3 video tools follow the same set: Motion poster needs `fl2va`, and the native latent-mask edits (Partial reshoot, Video edit, Subtitle erasure) need `t2va`, so a Ref2VA connection does not offer them. A job or tool task accepted before the declaration changed keeps running as accepted (see above). Without a declaration the modes are unchanged.

- Continuation requires the previous clip to come from the same weights: its job's frozen identity must equal the connection's current one. A clip from another weight set, including base H3 on the same server, is refused with `h3_weights_continuation_mismatch`, because the server would continue it without complaint.
- One address can declare one `partition`: OpenDirector treats an address as one server, which has one `--task-type`, so native H3 connections whose address is the same must declare the same partition. Once one of them declares a partition, a base connection to that address must declare it too; a declaration with only `partition` sends nothing and keeps the connection's weights identity, so its existing clips still continue and its cached Pipeline steps stay reused. A conflicting save is refused with `h3_partition_conflict`; FastH3 connections are not compared. Addresses are compared after removing a trailing slash, and the model ID is not compared. Two different addresses for one server, such as a tunnel and a proxy or a host alias, are not recognised as one server. The other way round, the [video gateway](video-gateway.md) serves several backends from one address and picks them by model ID, and that address still counts as one server: leave the partition of native H3 connections through the gateway undeclared, or connect to each backend at its own address.
- A server with capability discovery (`GET /v1/omni/capabilities`) also reports which tasks its `--task-type` excludes; OpenDirector applies that report and the declared partition together, so either can refuse a task and a declaration never reopens a task the server reports unsupported. The declared partition is the fallback for servers that do not publish one. The loaded adapter and the tasks it serves are not in that report, so they are always declared here.
- A FastH3 connection refuses adapter files named like LightX2V Turbo, Pika Flex Turbo, FlashGen or PAI Acc (`h3_weights_fasth3_family`): FastH3 runs its own fixed schedule and the server does not support those adapters on that checkpoint. The settings section warns as soon as such a file is entered.
- A Pipeline reuses a cached step only while the step's frozen weights match its connection's current declaration.
- These rules apply when a connection is saved. A declaration saved by an earlier version or edited by hand stays readable; submitting a job on it is refused with the code of the per-connection rule it breaks (`h3_weights_task_partition`, `h3_weights_fasth3_family`, `h3_weights_task_unsupported`). The comparison between connections (`h3_partition_conflict`) runs only when a connection is saved: two hand-edited connections to one address with different partitions are not refused at submission, and the server then refuses a task its `--task-type` excludes.

## API and CLI

The model settings API accepts `videoWeights` on `POST /api/model-configs`, `PATCH /api/model-configs/{id}` and per model in `modelOptions` of `POST /api/model-configs/batch` and `POST /api/model-configs/connections`. When every entry of a connection is refused, the response keeps the code `connection_entries_rejected` and lists each entry's own code (such as `h3_partition_conflict`) in `details.rejected`. Omitting the field on an edit keeps the saved declaration; `null` removes it. `opendirector model list` and `opendirector model show <id>` print it with the rest of the configuration.

```json
{
  "kind": "video",
  "url": "http://gpu-box:8292/v1",
  "modelId": "MiniMaxAI/MiniMax-H3",
  "connectionType": "self_hosted",
  "protocol": "vllm_omni",
  "videoWeights": {
    "partition": "ref2va",
    "lora": [{"name": "pika-4step", "path": "/models/pika/pika_h3_flex_turbo_4step_ref2va.safetensors", "scale": 1.0}],
    "numInferenceSteps": 4,
    "flowShift": 12,
    "audioFlowShift": 3
  }
}
```

| Code | Meaning |
| --- | --- |
| `h3_weights_invalid` | A cross-field rule failed, or a stored or internal declaration is malformed. Over HTTP a field of the wrong type or range is refused earlier as `invalid_input` |
| `h3_weights_connection` | The model is not MiniMax-H3 or FastH3 on vLLM-Omni |
| `h3_weights_fasth3_sampling` | A FastH3 connection declared more than ordinary adapters |
| `h3_weights_single_model` | One declaration was sent for several models in a batch |
| `h3_weights_fasth3_family` | A FastH3 connection declared a distilled adapter family |
| `h3_partition_conflict` | Another connection to the same address, the video gateway's included, declares another partition |
| `h3_weights_task_partition` | The declared tasks are outside the declared partition |
| `h3_weights_task_unsupported` | The job's task is outside the declared partition and tasks |
| `h3_weights_continuation_mismatch` | The previous clip came from other weights |
