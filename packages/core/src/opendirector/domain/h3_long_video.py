"""The self-hosted H3 long-video continuation services.

One job becomes a chain of MiniMax-H3 hops on the service, which also splices
the hops into the delivered video. A prompt is either one prompt for every hop
or a storyboard object the service plans its hops from.

Two services share one protocol. ``ref2va-long`` chains Ref2VA hops from
reference images, a video and audio. ``t2va-long`` chains text-to-video hops
from text alone; its hops have the image-only lengths.
"""
import json
import math
import re

from opendirector.domain.projects import ProjectError
from opendirector.domain.rule_facts import (LONG_VIDEO_FPS, LONG_VIDEO_HOP_FRAMES, LONG_VIDEO_RATIOS, LONG_VIDEO_ROW_LIMIT,
                                            LONG_VIDEO_SECONDS_MAX, LONG_VIDEO_SEED_LIMIT, LONG_VIDEO_T2VA_RATIOS)

H3_LONG_VIDEO_MODEL = 'ref2va-long'
H3_LONG_VIDEO_T2VA_MODEL = 't2va-long'
# The input-rule profile of each model the services offer.
H3_LONG_VIDEO_PROFILES = {H3_LONG_VIDEO_MODEL: 'h3-long-video', H3_LONG_VIDEO_T2VA_MODEL: 'h3-long-video-t2va'}
H3_LONG_VIDEO_RESOLUTION = '768P'
H3_LONG_VIDEO_RATIOS = LONG_VIDEO_RATIOS
H3_LONG_VIDEO_T2VA_RATIOS = LONG_VIDEO_T2VA_RATIOS
# Capabilities reach down to one continuation hop with a reference video (4.25 s); a whole job starts at 5 s.
H3_LONG_VIDEO_SECONDS = (4, LONG_VIDEO_SECONDS_MAX)
H3_LONG_VIDEO_JOB_SECONDS = (5, LONG_VIDEO_SECONDS_MAX)
# A five-minute 768P splice is about 150–200 MB at measured bitrates; the cap leaves room for busy footage.
H3_LONG_VIDEO_RESULT_BYTES = 512 * 1024 * 1024
H3_LONG_VIDEO_DEFAULT_SECONDS = 30
H3_LONG_VIDEO_DURATION_STOPS = (4, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, LONG_VIDEO_SECONDS_MAX)
H3_LONG_VIDEO_SEED_LIMIT = LONG_VIDEO_SEED_LIMIT
STORYBOARD_TYPES = ('single', 'segments', 'storyboard')
# Keys that only a storyboard uses: JSON carrying them must parse as one.
STORYBOARD_KEYS = {'segments', 'storyboard', 'scenes'}
# Every scene of a timed storyboard needs these texts to render each hop's prompt.
SCENE_TEXT = ('summary', 'shot', 'sound')
# Image-only lengths whose frames the service rounds up past its 15 s single request.
IMAGE_SINGLE_FRAMES = (346, 362)
REFERENCE_PLACEHOLDER = '<Reference>'


def text_only(model_id):
    """Whether a long-video model takes text alone: no reference images, video or audio."""
    return model_id == H3_LONG_VIDEO_T2VA_MODEL


def _check_model(model_id):
    if model_id not in H3_LONG_VIDEO_PROFILES:
        raise ProjectError('H3 长视频服务只提供 ref2va-long（全能参考）和 t2va-long（纯文本）两个模型。', 422,
                           code='h3_long_video_model')


def _seconds(model_id):
    # Only Ref2VA hops with a reference video are shorter than a whole job.
    return H3_LONG_VIDEO_JOB_SECONDS if text_only(model_id) else H3_LONG_VIDEO_SECONDS


def long_video_ratios(model_id):
    return H3_LONG_VIDEO_T2VA_RATIOS if text_only(model_id) else H3_LONG_VIDEO_RATIOS


def h3_long_video_capabilities(model_id=H3_LONG_VIDEO_MODEL):
    _check_model(model_id)
    low, high = _seconds(model_id)
    # Any length within the range is accepted (fractionalDuration): the service
    # aligns frames itself. The listed seconds are common stops within it.
    return {'outputs': [{'resolution': H3_LONG_VIDEO_RESOLUTION,
                         'durations': [second for second in H3_LONG_VIDEO_DURATION_STOPS if low <= second <= high]}],
            'defaultResolution': H3_LONG_VIDEO_RESOLUTION, 'defaultDuration': H3_LONG_VIDEO_DEFAULT_SECONDS,
            'dimensionStep': 2}


def _output_error(model_id=H3_LONG_VIDEO_MODEL):
    low, high = _seconds(model_id)
    if text_only(model_id):
        return ProjectError(f'H3 纯文本长视频支持 768P、{low}–{high} 秒的时长和 16:9、9:16、1:1 画幅。',
                            422, code='h3_long_video_output')
    return ProjectError(f'H3 长视频续写支持 768P 和 {low}–{high} 秒的时长，画幅由所选比例决定。',
                        422, code='h3_long_video_output')


def validate_h3_long_video_outputs(capabilities, model_id=H3_LONG_VIDEO_MODEL):
    low, high = _seconds(model_id)
    if any(item['resolution'].upper() != H3_LONG_VIDEO_RESOLUTION or item.get('width') is not None
           or item.get('height') is not None or any(not low <= second <= high for second in item['durations'])
           for item in capabilities['outputs']):
        raise _output_error(model_id)


def long_video_ratio(model_id, ratio):
    """The canvas ratio a job sends. A text-only job has no media to choose one from, so automatic is 16:9."""
    ratio = 'auto' if ratio in (None, 'auto', 'adaptive') else ratio
    if ratio == 'auto' and text_only(model_id):
        ratio = H3_LONG_VIDEO_T2VA_RATIOS[0]
    if ratio != 'auto' and ratio not in long_video_ratios(model_id):
        raise _output_error(model_id)
    return ratio


def _storyboard_error():
    return ProjectError('分镜 JSON 无效：segments 每段需要提示词和正时长；storyboard 的每个场景需要 t0/t1 和 summary、shot、sound 文字。',
                        422, code='h3_long_video_storyboard')


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _board(value):
    """The service storyboard a ``type``-tagged object describes, and its own length."""
    kind = value['type']
    if kind == 'single':
        single = value.get('prompt')
        if not isinstance(single, str) or not single.strip():
            raise _storyboard_error()
        return {'type': 'single', 'prompt': single.strip()}, None
    if kind == 'segments':
        segments = value.get('segments')
        if (not isinstance(segments, list) or not segments or any(
                not isinstance(item, dict) or not isinstance(item.get('prompt'), str) or not item['prompt'].strip()
                or not _number(item.get('duration')) or item['duration'] <= 0 for item in segments)):
            raise _storyboard_error()
        segments = [{'duration': float(item['duration']), 'prompt': item['prompt'].strip()} for item in segments]
        return {'type': 'segments', 'segments': segments}, sum(item['duration'] for item in segments)
    board = value.get('storyboard')
    scenes = board.get('scenes') if isinstance(board, dict) else None
    # The service renders every hop from these scene fields; its {name} tags
    # resolve only from each scene's (or event's) own subjects.
    if (not isinstance(scenes, list) or not scenes or any(
            not isinstance(scene, dict) or not _number(scene.get('t0')) or not _number(scene.get('t1'))
            or scene['t1'] <= scene['t0'] or not all(_text(scene.get(key)) for key in SCENE_TEXT)
            or not isinstance(scene.get('subjects', {}), dict) or not isinstance(scene.get('events', []), list)
            or any(not isinstance(event, dict) or not _number(event.get('t')) or not _text(event.get('text'))
                   for event in scene.get('events', []))
            for scene in scenes)):
        raise _storyboard_error()
    return {'type': 'storyboard', 'storyboard': board}, max(float(scene['t1']) for scene in scenes)


def parse_storyboard(prompt):
    """Read the service request a prompt describes.

    Returns ``storyboard``, ``opening``, ``total`` (seconds, or None to use the
    chosen duration), and the ``seed`` and ``aspectRatio`` the prompt fixes, if any.

    A storyboard is a JSON object whose ``type`` names a service storyboard, or
    the service's own request form ``{"storyboard": {...}, "duration", "seed",
    "aspect_ratio", "opening"}``. Other text, JSON-shaped or not, is one prompt
    sent unchanged, but storyboard-shaped JSON that does not parse is rejected
    rather than sent to every hop as text.
    """
    text = prompt.strip()
    single = dict(storyboard={'type': 'single', 'prompt': text}, opening=None, total=None, seed=None, aspectRatio=None)
    try:
        value = json.loads(text) if text.startswith('{') else None
    except ValueError:
        if any(f'"{key}"' in text for key in STORYBOARD_KEYS):
            raise _storyboard_error() from None
        return single
    if not isinstance(value, dict):
        return single
    request = {}
    if 'type' not in value and isinstance(value.get('storyboard'), dict):
        request, value = value, value['storyboard']
    if value.get('type') not in STORYBOARD_TYPES:
        if request or STORYBOARD_KEYS & set(value):
            raise _storyboard_error()
        return single
    board, total = _board(value)
    opening = request.get('opening', value.get('opening'))
    if opening is not None and not isinstance(opening, str):
        raise _storyboard_error()
    duration = request.get('duration', 0)
    if duration is None:
        duration = 0
    if not _number(duration) or duration < 0:
        raise _storyboard_error()
    if duration and board['type'] != 'segments':
        total = float(duration)
    seed = request.get('seed')
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < H3_LONG_VIDEO_SEED_LIMIT):
        raise ProjectError(f'分镜请求的 seed 须为 0–{H3_LONG_VIDEO_SEED_LIMIT - 1} 的整数。', 422, code='h3_long_video_storyboard')
    ratio = request.get('aspect_ratio') or None
    if ratio is not None and ratio not in ('auto', *H3_LONG_VIDEO_RATIOS):
        raise _output_error()
    opening = (opening.strip() or None) if opening else None
    return dict(storyboard=board, opening=opening, total=total, seed=seed, aspectRatio=ratio)


def storyboard_text(prompt, prompt_content):
    """The prompt text a storyboard is read from before references are rendered.

    References become a quote-free placeholder, as their rendered tags are, so a
    storyboard parses the same way when the job is accepted and when it runs.
    """
    if prompt_content is None:
        return prompt
    return ''.join(part['text'] if part['type'] == 'text' else REFERENCE_PLACEHOLDER for part in prompt_content)


def _check_intent(config, intent):
    """The video capabilities a job of this configuration runs with, once its mode and resolution are checked."""
    model = config['modelId']
    caps = config.get('videoCapabilities') or h3_long_video_capabilities(model)
    validate_h3_long_video_outputs(caps, model)
    if intent.get('videoMode', 'reference') != 'reference':
        if text_only(model):
            raise ProjectError('H3 纯文本长视频只用文字生成，请使用参考模式且不连接媒体参考。', 422, code='h3_long_video_inputs')
        raise ProjectError('H3 长视频续写只支持参考模式：用图片、视频或音频作参考。', 422, code='h3_long_video_inputs')
    if intent.get('resolution', 'auto') not in ('auto', H3_LONG_VIDEO_RESOLUTION):
        raise _output_error(model)
    return caps


def h3_long_video_parameters(config, intent, prompt, seed, *, has_video=False):
    """Fix one job's request: total length, canvas ratio and seed.

    The seed is the pasted request's, then the node's fixed seed, then the one drawn for this job.
    """
    model = config['modelId']
    caps = _check_intent(config, intent)
    request = parse_storyboard(prompt)
    if text_only(model) and request['storyboard']['type'] == 'storyboard':
        raise ProjectError('带时间的分镜只用于参考视频改风格；纯文本长视频请用一段文字或 segments 分段。', 422,
                           code='h3_long_video_storyboard')
    total = request['total']
    seconds = total if total is not None else intent.get('durationSeconds') or caps['defaultDuration']
    low, high = H3_LONG_VIDEO_JOB_SECONDS
    if not low <= seconds <= high:
        raise ProjectError(f'H3 长视频续写当前支持 {low}–{high} 秒，所选或分镜给出的总时长为 {seconds:g} 秒。',
                           422, code='h3_long_video_output')
    # An image-only Ref2VA job of up to 362 frames is one service request, which the server caps at
    # 15 s; lengths that align to 346–362 frames would be rejected at its first hop. A text-only
    # service sends those frames as one request too.
    if (not has_video and not text_only(model)
            and IMAGE_SINGLE_FRAMES[0] <= round(seconds * 24) <= IMAGE_SINGLE_FRAMES[1]):
        raise ProjectError('只用图片时，服务无法生成约 14.4–15.1 秒的视频，请改为 14.3 秒以内或 15.2 秒以上。',
                           422, code='h3_long_video_output')
    # A pasted service request reproduces itself: its seed and ratio replace the node's.
    ratio = long_video_ratio(model, request['aspectRatio'] or intent.get('aspectRatio'))
    fixed = request['seed'] if request['seed'] is not None else intent.get('seed')
    return dict(duration=seconds, aspect_ratio=ratio, resolution=H3_LONG_VIDEO_RESOLUTION,
                seed=fixed if fixed is not None else seed % H3_LONG_VIDEO_SEED_LIMIT,
                storyboard_type=request['storyboard']['type'])



# A board is one long video laid out as rows, one row per hop. The service plans
# hops from the total length, so every row has the length of its hop: the first
# hop of the chain, then the new frames of each continuation (a 22-frame overlap
# with the previous hop is generated again and hidden by the splice).
H3_LONG_VIDEO_FPS = LONG_VIDEO_FPS
H3_LONG_VIDEO_HOP_FRAMES = {False: LONG_VIDEO_HOP_FRAMES['image'], True: LONG_VIDEO_HOP_FRAMES['video']}


def row_seconds(hop, has_video):
    first, step = H3_LONG_VIDEO_HOP_FRAMES[bool(has_video)]
    return (first if hop == 0 else step) / H3_LONG_VIDEO_FPS


def board_seconds(rows, has_video):
    first, step = H3_LONG_VIDEO_HOP_FRAMES[bool(has_video)]
    return (first + step * (rows - 1)) / H3_LONG_VIDEO_FPS


def board_row_limit(has_video):
    return LONG_VIDEO_ROW_LIMIT['video' if has_video else 'image']


# Every attempt on one service job shares the job's ID. A re-roll adds the
# revision it produced and a hop result adds its hop: ``od_….r2.h5``.
_ATTEMPT = re.compile(r'(?P<job>[A-Za-z0-9][A-Za-z0-9_-]{0,90})(?:\.r(?P<revision>[1-9]\d{0,5}))?(?:\.h(?P<hop>\d{1,3}))?')


def service_attempt(external_id):
    """(service job ID, revision or None, hop or None) of an attempt's external ID."""
    match = _ATTEMPT.fullmatch(external_id or '')
    if not match:
        raise ProjectError('长视频任务编号无效。', 422, code='h3_long_video_inputs')
    return (match['job'], int(match['revision']) if match['revision'] else None,
            int(match['hop']) if match['hop'] is not None else None)


def attempt_id(job, revision, hop=None):
    value = job if revision == 1 and hop is None else f'{job}.r{revision}'
    return value if hop is None else f'{value}.h{hop}'


def run_scope(parameters):
    """What the board run of a lead or row job regenerated: 'create', 'hop' or 'onward'."""
    if 'board' in parameters:
        return 'create' if parameters['board']['create'] else parameters['board'].get('scope', 'onward')
    return 'create' if not parameters['hop'].get('key') else parameters['hop'].get('scope', 'onward')


def board_parameters(config, intent, seeded, seed):
    """A board run's request: the lead's whole length and seed, or one row's hop length."""
    _check_intent(config, intent)
    ratio = long_video_ratio(config['modelId'], intent.get('aspectRatio'))
    if 'hop' in seeded:
        hop = seeded['hop']
        return dict(duration=row_seconds(hop['index'], hop['hasVideo']), aspect_ratio=ratio,
                    resolution=H3_LONG_VIDEO_RESOLUTION, hop=hop)
    board = seeded['board']
    # A re-roll continues the service job, which keeps the seed it was created with;
    # a new service job takes the final node's fixed seed when it has one.
    seed = next((value for value in (board.get('seed'), intent.get('seed')) if value is not None), seed % H3_LONG_VIDEO_SEED_LIMIT)
    return dict(duration=board_seconds(board['count'], board['hasVideo']), aspect_ratio=ratio,
                resolution=H3_LONG_VIDEO_RESOLUTION, seed=seed, storyboard_type='segments', board={**board, 'seed': seed})
