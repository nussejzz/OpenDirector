# vLLM-Omni 连接上的 H3 LoRA 与采样

[English](h3-lora.md)

自部署 [vLLM-Omni](https://github.com/vllm-project/vllm-omni) 的 MiniMax-H3 或 FastH3 视频连接可以声明服务端运行的权重：Pika Flex Turbo、LightX2V Turbo、FlashGen、PAI Acc 等 LoRA，以及这些 LoRA 要求的步数、流偏移和采样器。该连接的每个任务都会带上这些字段，包括生成节点和 H3 视频工具（动态海报、局部重拍、视频编辑、字幕擦除）。以服务端为准：服务端按已加载的 LoRA 检查每个请求，不匹配就拒绝；OpenDirector 不重复校验 LoRA 文件。

## 声明内容

`videoWeights` 是视频模型配置的可选字段，未填写的项不发送。

| 字段 | 取值 | 发送为 |
| --- | --- | --- |
| `partition` | `fl2va`、`ref2va`、`combined` | 不发送；即服务端的 `--task-type` |
| `tasks` | `t2va`、`fl2va`、`ref2va` 的子集 | 不发送；当前权重能完成的任务 |
| `delivery` | `request`（默认）、`server_merged` | `server_merged` 不发送 `lora` |
| `lora` | 一项 `{name, path, scale}`；`path` 是服务端上的文件，`scale` 为 0–10（默认 1） | `lora` |
| `numInferenceSteps` | 1–1000 | `num_inference_steps` |
| `flowShift` | 大于 0 | `flow_shift` |
| `audioFlowShift` | 大于 0 | `extra_params.audio_flow_shift` |
| `sampler` | `euler`、`res_multistep`、`heun`、`dpmpp_2m` | `extra_params.sampler` |

LoRA 按 vLLM-Omni 部署文档的写法发送对象 `{"name", "path", "scale"}`。一份声明只填一个 LoRA：vLLM-Omni 文档为多个 LoRA 给出了数组写法，但 OpenDirector 还没有在 GPU 服务上跑过，所以暂不提供叠加多个 LoRA。

没有 `videoWeights` 的连接，发送的请求与增加这个字段之前完全相同。原版 H3 不需要声明，OpenDirector 也不会在请求中补发 `num_inference_steps=50`。vLLM-Omni 部署文档把服务端默认值称为 50 点采样表，vLLM-Omni 的 LoRA 文档把 `num_inference_steps` 计为去噪更新次数（N 点采样表对应 N−1 次更新），因此显式发送 50 可能与默认采样表不同；这一点尚未实测。

FastH3 使用固定的采样设置（8 步、guidance 1、音频流偏移 3；首尾帧模式为 20 步）。FastH3 连接只能声明一个普通 LoRA，保存连接时填写其他任何字段（步数、流偏移、采样器、加载方式、分区、任务）都会被拒绝；若有人手工改过已保存的声明，生成任务和 FastH3 视频工具任务都会以同一错误码拒绝。

要在同一请求上比较不同权重，请固定节点的 `seed`（见[视频模型能力](video-model-capabilities.zh-CN.md)）；FastH3 仍为每个任务抽取一个种子。

## 在模型设置中填写

打开「设置 › 模型接入 › 视频模型」，管理一个 vLLM-Omni 服务。展开模型详情和「参考与输出能力」，再展开「H3 权重（LoRA 与采样）」。MiniMax-H3 和 FastH3 模型会显示这一节；FastH3 只显示 LoRA，把模型切换为 FastH3 时只保留其 LoRA，被隐藏字段的错误也一并清除。

1. 添加 LoRA：填写名称和服务端上的文件路径。一个连接只填一个 LoRA。
2. 这一节会显示文件名匹配到的预设。「按文件名填写」按当前输入的路径读取预设，填入它公布的分区、任务、步数、流偏移、采样器和强度，所有字段仍可修改。所选分区以外的任务不能勾选。步数为不超过 1000 的整数，流偏移大于 0 且不超过 100，强度为 0–10。
3. 字段下方列出服务端对这套权重适用的规则。它们只是说明：OpenDirector 按填写内容保存，由服务端决定是否接受。
4. 保存服务。画布的模型选择会把它显示为 `MiniMax-H3 · <LoRA 名称> · <n> 步`。

| 预设 | 识别的文件 | 填入 | 显示的规则 |
| --- | --- | --- | --- |
| Pika Flex Turbo | `pika_h3_flex_turbo_<n>step[_draft\|_hd]_<fl2va\|ref2va>[_lite_rK].safetensors` | 文件对应的分区、`n` 步、流偏移 6（FL2VA）或 12（Ref2VA）、音频流偏移 3 | 需要 `--task-type` 与文件一致的专用服务；完整版文件会把 LoRA 缓冲秩提高到 768 |
| LightX2V Turbo | 发布的 9 个 `minimax_h3_<fl2v\|ref2v>_turbo_…` 文件 | 步数；`_768p` 文件流偏移 6（`8step_v1.2` 为 12），其他为 12；音频流偏移 3；`fl2v` 任务为 `t2va`、`fl2va`（Ref2VA 服务上的 `8step_v1.2` 为 `ref2va`）；`ref2v` 分区和任务为 `ref2va` | 路径必须是 `--lora-path` 文件；强度乘在文件自带的 alpha 上；`ref2v` 需要 `--task-type ref2va`；Ref2VA 服务拒绝其他 `fl2v` 文件；ComfyUI 导出版会被拒绝 |
| FlashGen | `minimax_h3_t2va_flashgen_4step_v1.0_768p_bf16.safetensors`（T2VA v1）；其他名称含 `flashgen` 的文件只识别为 FlashGen | v1：4 步、任务 `t2va`，未声明分区时填 `fl2va`；其他文件：不填，因为 v2 的文件名没有公布 | 只能运行时加载，不能叠加；v2 导出版的强度 1.0、流偏移 12、音频流偏移 3 需自行填写；分步执行需要填写步数 |
| PAI Acc | `MiniMax-H3-<FL2VA\|Ref2VA>-Acc-8Step.safetensors` | 文件对应的分区、8 步、流偏移 12、音频流偏移 3、`euler`、强度 1.0 | combined 服务、分步执行、合并加载或 `tea_cache` 下会被拒绝；保留文件名 |
| 服务端固定采样 | 不填 LoRA，只填步数 | 不填 | 服务端可能拒绝任何 `lora` 字段 |
| 自定义 | 其他文件 | 不填 | 服务端可能按文件元数据校验 |

`POST /api/model-configs/h3-weights` 为草稿连接返回同样的预设、填写内容和提示代码；它不访问服务端，也不保存任何内容。

## 已受理的任务保留自己的权重

任务受理时，声明及其标识会固定到任务的接口参数（`h3Weights`）里。标识只覆盖请求实际携带的字段：`delivery` 与 LoRA、步数、流偏移和采样器；`partition` 和 `tasks` 不随请求发送，也不改变标识，只声明这两项的连接与未声明的连接标识相同。请求按固定下来的副本构建，之后再修改连接，不会影响已排队或正在运行的任务。恢复任务和自动采用结果都会比较固定下来的标识与连接当前的标识：连接改过之后，恢复会停下任务等待确认，已完成的结果只作为候选，不会替换当前结果。派发或恢复已受理的任务时，按随任务固定下来的声明检查生成模式，所以之后只声明 `partition` 或 `tasks` 不会让它停下，即使新的声明已不再提供它的模式。已受理的工具任务沿用受理时的连接，并比较同一个标识：只声明 `partition` 或 `tasks` 不会让它停下，即使新的声明已不再提供它的任务；运行前权重改了，任务会停止并提示新建尝试，已发出的远端调用也不会通过改过的连接查询或取消。

## 同一服务上的多套权重

每套权重各是一个模型配置。要在同一台服务上同时使用原版 H3 和某个 LoRA，把同一地址、同一模型 ID 作为两个服务分别添加，只在其中一个上声明权重。在一台以单个 Pika 4 步文件启动的 Ref2VA vLLM-Omni 服务上（`--lora-backend peft`，按请求执行），通过两个这样的连接交替发送原版和 Pika 任务（原版、Pika、原版、Pika，同一种子），两次原版输出逐字节相同，两次 Pika 输出也逐字节相同，即 Pika 请求之后不带 `lora` 的请求仍按原版权重运行。其他服务、后端和 LoRA 尚未实测。

## 服务端前提

- 用 `--lora-backend peft`（默认）和运行时加载启动服务。`--lora-application merged` 会拒绝按请求选择 LoRA；这种服务请声明 `delivery: server_merged`。
- 启动时的 `--task-type` 与声明的 `partition` 一致。Pika Flex Turbo 文件和 LightX2V 的 `ref2v` 专用文件需要与文件一致的专用 `--task-type ref2va` 或 `fl2va` 服务。
- 按 LoRA 自己的约定发送。Pika `pika_h3_flex_turbo_<n>step…` 文件使用 `n` 步，流偏移 6（FL2VA 文件）或 12（Ref2VA 文件），音频流偏移 3。服务端的流偏移默认是 12，所以流偏移为 6 的文件必须声明 6。
- LightX2V Turbo：`path` 必须是服务端用 `--lora-path` 预加载的那个文件，并保留发布时的文件名。
- 用 `--step-execution` 启动的服务，对自带采样表的 LoRA 需要显式声明 `numInferenceSteps`。

## 模式、接续与复用跟随权重

原版 H3 连接提供哪些模式，由声明的 `partition` 和 `tasks` 决定。FL2VA 服务提供 `t2va` 和 `fl2va`，Ref2VA 服务提供 `ref2va`，combined 服务或未声明分区时三种都提供；`tasks` 只能在此基础上缩小，保存时列出分区以外的任务会被拒绝，错误码 `h3_weights_task_partition`。首帧模式对应 `t2va`（无图片）或 `fl2va`（一张首帧），素材参考模式对应 `ref2va`，接续对应 `t2va`（只有文本）或 `ref2va`（带图片、音频或参考视频）。实际任务不在范围内的提交会被拒绝，错误码 `h3_weights_task_unsupported`。H3 视频工具遵循同一范围：动态海报需要 `fl2va`，原版的潜变量蒙版编辑（局部重拍、视频编辑、字幕擦除）需要 `t2va`，所以 Ref2VA 连接不提供这些工具。声明改动之前已受理的生成任务和工具任务都按受理时的状态继续运行（见上文）。没有声明时模式不变。

- 接续要求上一段视频来自同一套权重：其任务固定下来的标识必须与连接当前的标识相同。来自另一套权重的视频，包括同一服务上的原版 H3，会被拒绝，错误码 `h3_weights_continuation_mismatch`；否则服务端会照常接续而不提示。
- 一个地址只能声明一个 `partition`：OpenDirector 把一个地址视为一台服务，而一台服务只有一个 `--task-type`，所以地址相同的原版 H3 连接必须声明相同的分区。其中一个声明了分区后，连到这个地址的原版连接也要声明同一分区；只填 `partition` 的声明不发送任何字段，也不改变连接的权重标识，所以已有片段仍可接续，Pipeline 已缓存的步骤仍会复用。冲突的保存会被拒绝，错误码 `h3_partition_conflict`；FastH3 连接不参与比较。地址去掉末尾的斜杠后比较，不比较模型 ID。同一台服务的两个不同地址（例如隧道和代理，或主机别名）不会被识别为同一台服务。反过来，[视频转发层](video-gateway.zh-CN.md)用一个地址按模型 ID 分流到多个后端，这个地址仍算作一台服务：经转发层接入的原版 H3 连接请不要声明分区，或改为分别连接各后端自己的地址。
- 支持能力发现（`GET /v1/omni/capabilities`）的服务也会报告其 `--task-type` 排除了哪些任务；OpenDirector 同时应用该报告和声明的分区，两者任一都可以拒绝任务，声明不会重新放开服务报告为不支持的任务。声明的分区用于没有发布分区信息的服务。已加载的 LoRA 及其可服务的任务不在该报告中，因此始终在这里声明。
- FastH3 连接拒绝按 LightX2V Turbo、Pika Flex Turbo、FlashGen 或 PAI Acc 命名的 LoRA 文件（`h3_weights_fasth3_family`）：FastH3 使用自己的固定采样，服务端在该检查点上也不支持这些 LoRA。设置页在填入这类文件时就会提示。
- 流水线只有在步骤固定下来的权重与其连接当前的声明一致时，才复用缓存的步骤。
- 这些规则在保存连接时检查。旧版本保存的或手工改过的声明仍可读取；在其上提交任务时，按它违反的单个连接规则返回对应错误码（`h3_weights_task_partition`、`h3_weights_fasth3_family`、`h3_weights_task_unsupported`）。连接之间的分区比较（`h3_partition_conflict`）只在保存连接时进行：手工改成同一地址、不同分区的两个连接在提交时不会被拒绝，服务端会拒绝其 `--task-type` 排除的任务。

## API 与命令行

模型设置 API 在 `POST /api/model-configs`、`PATCH /api/model-configs/{id}` 中接受 `videoWeights`，在 `POST /api/model-configs/batch` 和 `POST /api/model-configs/connections` 中按模型写在 `modelOptions` 里。一个连接的所有条目都被拒绝时，响应的错误码仍是 `connection_entries_rejected`，并在 `details.rejected` 中列出每个条目自己的错误码（例如 `h3_partition_conflict`）。编辑时省略该字段保留原声明，传 `null` 删除。`opendirector model list` 和 `opendirector model show <id>` 会和其他配置一起输出它。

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

| 错误码 | 含义 |
| --- | --- |
| `h3_weights_invalid` | 跨字段规则不满足，或已保存、内部传入的声明格式无效；经 HTTP 提交时，字段类型或取值范围不对会先以 `invalid_input` 拒绝 |
| `h3_weights_connection` | 该模型不是 vLLM-Omni 上的 MiniMax-H3 或 FastH3 |
| `h3_weights_fasth3_sampling` | FastH3 连接声明了普通 LoRA 以外的内容 |
| `h3_weights_single_model` | 批量保存时同一份声明发给了多个模型 |
| `h3_weights_fasth3_family` | FastH3 连接声明了蒸馏加速类 LoRA |
| `h3_partition_conflict` | 同一地址（包括视频转发层的地址）的另一个连接声明了不同的分区 |
| `h3_weights_task_partition` | 声明的任务不属于声明的分区 |
| `h3_weights_task_unsupported` | 任务不在声明的分区和任务范围内 |
| `h3_weights_continuation_mismatch` | 上一段视频来自另一套权重 |
