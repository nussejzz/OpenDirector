"""Self-hosted H3 long-video continuation jobs.

The service plans a chain of MiniMax-H3 hops from a storyboard, runs them one
at a time, splices them once and serves the final MP4. OpenDirector submits
one job, polls it by its durable ID and downloads that final file from the
configured service only. A Ref2VA service (``ref2va-long``) also receives the
reference images, video and audio; a text-to-video service (``t2va-long``)
receives text only, and its storyboards, re-rolls and regens name no images.

A board job is the lead of a board run: it creates a service job whose segments
are the board rows, each with its own images, re-rolls the latest one from a
hop with the rows' current prompts and images, or regenerates that one hop
between the hops before and after it. Each regenerated row has its own job,
which waits for its hop in that revision and delivers the hop's clip. Both keep
the seams the service checked in that revision as facts of their result.
"""
import asyncio
import json
import math
import re
import time
from urllib.parse import quote, urlsplit

import httpx

from opendirector.domain.generation import GenerationError, GenerationFailure
from opendirector.domain.h3_long_video import (H3_LONG_VIDEO_PROFILES, H3_LONG_VIDEO_RATIOS, H3_LONG_VIDEO_RESULT_BYTES,
                                               attempt_id, h3_long_video_capabilities, parse_storyboard, row_seconds,
                                               run_scope, service_attempt, text_only)
from opendirector.domain.projects import ProjectError
from opendirector.integrations.fasth3 import reference_tags
from opendirector.integrations.generation_errors import checked, protocol_failure, provider_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.reference_inputs import image_type, reference_text, references
from opendirector.integrations.volcengine import VolcengineGeneration, bounded
from opendirector.media.probe import require_ffprobe

JOB_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,90}')
IMAGE_SUFFIXES = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp'}
LIMITS = {'image': 9, 'video': 1, 'audio': 3}
ACTIVE = {'queued', 'running', 'splicing'}
JOB_IMAGES = 200
# A row job whose service job never appears gives up once its lead has stopped, or after this long.
FOLLOW_GRACE_SECONDS = 1800
EDIT_CODE = re.compile(r'[a-z][a-z_]{0,59}')
LATENTS = ('tail', 'parent', 'server')
REFUSALS = {'latents_missing', 'regen_unsupported', 'geometry', 'inconsistent', 'neighbour_unfinished', 'busy', 'not_found'}
SEAM_STATUS = {'match', 'mismatch', 'review'}
HOP_EDIT_ZH = {
    'h3_hop_edit_latents_missing_tail': '服务端已经没有下一跳的 latent，无法只重做这一跳。',
    'h3_hop_edit_latents_missing_parent': '服务端已经没有上一跳的 latent，只重做这一跳和往后重做都做不了。',
    'h3_hop_edit_latents_missing_server': '长视频服务重启过且没有开启 latent 落盘，这条长视频已经不能续写。',
    'h3_hop_edit_regen_unsupported': '这一行暂不支持只重做这一跳（长视频服务版本较旧、首行需要服务端支持，或带参考视频的板暂不支持）。',
    'h3_hop_edit_geometry': '这条长视频的跳长度与服务端记录不一致。',
    'h3_hop_edit_inconsistent': '上一次往后重做没有完成，第 {hop} 行之后还是旧内容。',
    'h3_hop_edit_neighbour_unfinished': '相邻的跳还没有生成完成。',
    'h3_hop_edit_busy': '这条长视频正在生成。',
    'h3_hop_edit_not_found': '长视频服务里已经没有这条任务（服务换了数据目录或任务被删除）。',
    'other': '长视频服务没能完成这次单跳重做。',
}
HOP_EDIT_SUGGESTION_ZH = {
    'h3_hop_edit_latents_missing_tail': '请改用"从这一跳往后全部重做"。',
    'h3_hop_edit_latents_missing_parent': '请从成片节点整条重新生成。',
    'h3_hop_edit_latents_missing_server': '请从成片节点整条重新生成。',
    'h3_hop_edit_regen_unsupported': '请改用"从这一跳往后全部重做"。',
    'h3_hop_edit_geometry': '请从成片节点整条重新生成。',
    'h3_hop_edit_inconsistent': '请先在第 {hop} 行选"从这一跳往后全部重做"。',
    'h3_hop_edit_neighbour_unfinished': '请等它完成，或从没完成的那一行往后重做。',
    'h3_hop_edit_busy': '请等它完成后再提交。',
    'h3_hop_edit_not_found': '请从成片节点重新生成。',
    'other': '请查看服务日志后重试。',
}
INCONSISTENT_LATER_ZH = ('上一次往后重做没有完成，后面几跳还是旧内容。', '请先在没完成的那一行选"从这一跳往后全部重做"。')


def _inputs_error(message):
    return ProjectError(message, 422, code='h3_long_video_inputs')


def _board_error(message, status=422):
    return ProjectError(message, status, code='h3_long_video_board')


def hop_edit_failure(code, *, which=None, hop=None, http_status=409, stage='submit'):
    """A hop edit the service refused or could not finish, named by its code for both languages.

    Missing latents the service names no owner for count as the server's; an unfinished chain
    without ``hop`` names no row.
    """
    provider_code = f'h3_hop_edit_{code}' + (f'_{which if which in LATENTS else "server"}' if code == 'latents_missing' else '')
    message = HOP_EDIT_ZH.get(provider_code, HOP_EDIT_ZH['other'])
    suggestion = HOP_EDIT_SUGGESTION_ZH.get(provider_code, HOP_EDIT_SUGGESTION_ZH['other'])
    if hop is None and code == 'inconsistent':
        message, suggestion = INCONSISTENT_LATER_ZH
    row = (hop or 0) + 1
    return GenerationError(GenerationFailure(
        category='input' if code in REFUSALS else 'provider', stage=stage, httpStatus=http_status,
        providerCode=provider_code, providerStatus='failed', message=message.format(hop=row),
        suggestion=suggestion.format(hop=row)), status=409)


def _count(value):
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


def _measure(value):
    return round(value, 4) if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) else None


def _seam(value):
    entry = value.get('entry')
    lag = value.get('audio_lag_samples')
    return dict(hop=value['hop'], status=value['status'], overlapOk=value.get('overlap_ok') is True,
                videoIdentical=value.get('video_identical') is True, audioXcorr=_measure(value.get('audio_xcorr')),
                audioLagSamples=lag if isinstance(lag, int) and not isinstance(lag, bool) else None,
                entry=dict(flag=entry['flag'], W=_measure(entry.get('W')), entry=_measure(entry.get('entry')),
                           stepDb=_measure(entry.get('step_db')), lfDb=_measure(entry.get('lf_db')))
                if isinstance(entry, dict) and entry.get('flag') in {'ok', 'review'} else None)


def _seams(values):
    """The seams a revision's splice checked, as OpenDirector keeps them."""
    if not isinstance(values, list) or not all(isinstance(value, dict) and _count(value.get('hop'))
                                               and value.get('status') in SEAM_STATUS for value in values):
        return None
    return [_seam(value) for value in values]


def _tail_lock(value):
    if not isinstance(value, dict) or not _count(value.get('hop')) or not isinstance(value.get('identical'), bool):
        return None
    return dict(hop=value['hop'], identical=value['identical'])


def _revision_facts(job, revision):
    """The tries, seams and tail lock the service recorded for one revision of its job."""
    revisions = job.get('revisions')
    record = revisions.get(str(revision)) if isinstance(revisions, dict) else None
    if not isinstance(record, dict):
        return {}
    tries = record.get('tries')
    return dict(tries=tries if isinstance(tries, list) and all(_count(value) for value in tries) else None,
                seams=_seams(record.get('seams')), tailLock=_tail_lock(record.get('tail_lock')))


class H3LongVideoGeneration(VolcengineGeneration):
    def validate(self, kind, config):
        if kind != 'video':
            raise ProjectError('H3 长视频续写服务只用于视频生成。', 422, code='h3_long_video_model')
        h3_long_video_capabilities(config['modelId'])
        require_ffprobe()

    def prepare_inputs(self, project_id, task, config, *, complete=True):
        self.validate(task['kind'], config)
        textual = text_only(config['modelId'])
        profile = H3_LONG_VIDEO_PROFILES[config['modelId']]
        if task.get('videoMode', 'reference') != 'reference':
            raise _inputs_error('H3 纯文本长视频只用文字生成，请使用参考模式且不连接媒体参考。' if textual
                                else 'H3 长视频续写只支持参考模式：用图片、视频或音频作参考。')
        params = task.get('parameters') or {}
        if 'hop' in params:
            self._row(project_id, task, f'第 {params["hop"]["index"] + 1} 行',
                      require_image=complete and not params['hop']['hasVideo'] and not textual, textual=textual)
            return dict(profile=profile, hop=params['hop']['index'])
        if 'board' in params:
            return {**self._board_inputs(project_id, task, params['board'], textual), 'profile': profile}
        files, sources, manifest, context = [], [], [], []
        counts = dict.fromkeys(LIMITS, 0)
        for blob, meta, kind in references(self.store, project_id, task['referenceIds']):
            entry = dict(assetId=str(meta['id']), fingerprint=meta['fingerprint'], kind=kind, transmission='content')
            if kind == 'text':
                context.append(reference_text(blob))
                manifest.append({**entry, 'role': 'text'})
                continue
            if textual:
                raise _inputs_error('H3 纯文本长视频不接受图片、视频或音频参考；文本参考会并入提示词。')
            if kind not in LIMITS:
                raise _inputs_error('H3 长视频续写只接受图片、视频、音频和文本参考。')
            counts[kind] += 1
            if kind == 'image':
                mime = image_type(blob)
                if mime not in IMAGE_SUFFIXES:
                    raise _inputs_error('参考图片须为 PNG、JPEG 或 WebP。')
                files.append(('images', (f'image{counts[kind]}{IMAGE_SUFFIXES[mime]}', blob, mime)))
            else:
                files.append(('video' if kind == 'video' else 'audios', (meta['name'], blob, meta['type'])))
            sources.append((meta, kind))
            manifest.append({**entry, 'role': 'reference'})
        if any(counts[kind] > limit for kind, limit in LIMITS.items()):
            raise _inputs_error('H3 长视频续写最多使用 1 段参考视频、9 张图片和 3 段音频。')
        if complete and not textual and not counts['image'] and not counts['video']:
            raise _inputs_error('H3 长视频续写需要至少一张参考图片或一段参考视频。')
        tags = reference_tags(sources)
        content = task.get('promptContent')
        if content is None:
            text = task['prompt']
            # A plain prompt without positioned references still names each one.
            hints = ''.join(f'\n{meta["name"]}：{tags[meta["id"]]}' for meta, _ in sources if tags[meta['id']] not in text)
        else:
            text = ''.join(part['text'] if part['type'] == 'text' else tags.get(part['assetId'], part['name'])
                           for part in content)
            hints = ''
        request = parse_storyboard(text)
        board, opening = request['storyboard'], request['opening']
        extra = hints + ''.join('\n' + item for item in context)
        if board['type'] == 'single':
            board['prompt'] += extra
        elif board['type'] == 'segments':
            for segment in board['segments']:
                segment['prompt'] += extra
        else:
            if not counts['video']:
                # The service writes every timed-storyboard hop as a restyle of <Video 1> and its soundtrack.
                raise ProjectError('带时间的分镜只用于参考视频改风格；纯文本长视频请用一段文字或 segments 分段。' if textual
                                   else '带时间的分镜只用于参考视频改风格；只用图片时请用 segments 分段。', 422,
                                   code='h3_long_video_storyboard')
            if context:
                raise ProjectError('带时间的分镜不能再附加文本参考，请把文字写进分镜。', 422, code='h3_long_video_storyboard')
        return dict(profile=profile, storyboard=board, opening=opening, files=files, references=manifest,
                    hasVideo=bool(counts['video']))

    def _row(self, project_id, row, label, *, require_image, textual=False):
        """One row's hop prompt with its own images numbered from <Picture 1>, and those images."""
        images, sources, context = [], [], []
        for blob, meta, kind in references(self.store, project_id, row['referenceIds']):
            if kind == 'text':
                context.append(reference_text(blob))
                continue
            if textual:
                raise _board_error(f'{label}只接受文本参考：纯文本长视频不使用分镜图、参考视频或音频。')
            if kind != 'image':
                raise _board_error(f'{label}只接受分镜图和文本参考；参考视频和音频请连到成片节点。')
            mime = image_type(blob)
            if mime not in IMAGE_SUFFIXES:
                raise _inputs_error('参考图片须为 PNG、JPEG 或 WebP。')
            images.append((meta, blob, mime))
            sources.append((meta, kind))
        if len(images) > LIMITS['image']:
            raise _board_error(f'{label}最多使用 {LIMITS["image"]} 张分镜图。')
        if require_image and not images:
            raise _board_error(f'{label}需要至少一张分镜图：生成分镜图后连到这一行的视频节点。')
        tags = reference_tags(sources)
        content = row.get('promptContent')
        if content is None:
            text = row['prompt']
            hints = ''.join(f'\n{meta["name"]}：{tags[meta["id"]]}' for meta, _ in sources if tags[meta['id']] not in text)
        else:
            text = ''.join(part['text'] if part['type'] == 'text' else tags.get(part['assetId'], part['name'])
                           for part in content)
            hints = ''
        prompt = (text + hints + ''.join('\n' + item for item in context)).strip()
        if not prompt:
            raise _board_error(f'{label}缺少视频提示词。')
        return prompt, images

    def _board_inputs(self, project_id, task, board, textual=False):
        """Segments of a board run: each row's hop prompt and, unless the service is text-only, the indexes of its own images."""
        files, manifest, context = [], [], []
        counts = dict.fromkeys(LIMITS, 0)
        for blob, meta, kind in references(self.store, project_id, task['referenceIds']):
            entry = dict(assetId=str(meta['id']), fingerprint=meta['fingerprint'], kind=kind, transmission='content')
            if kind == 'text':
                context.append(reference_text(blob))
                manifest.append({**entry, 'role': 'text'})
                continue
            if textual:
                raise _board_error('纯文本长视频的成片节点只接受文本参考。')
            if kind not in {'video', 'audio'}:
                raise _board_error('成片节点只接受参考视频、音频和文本参考；分镜图请连到各行的视频节点。')
            counts[kind] += 1
            files.append(('video' if kind == 'video' else 'audios', (meta['name'], blob, meta['type'])))
            manifest.append({**entry, 'role': 'reference'})
        if counts['video'] > LIMITS['video'] or counts['audio'] > LIMITS['audio']:
            raise _board_error('成片节点最多使用 1 段参考视频和 3 段音频。')
        if bool(counts['video']) != board['hasVideo']:
            raise _board_error('参考视频已变化，请重新提交。')
        uploads, index, segments, prompts, chosen = [], {}, [], {}, {}
        extra = ''.join('\n' + item for item in context)
        for row in board['rows']:
            prompt, images = self._row(project_id, row, f'第 {row["hop"] + 1} 行',
                                       require_image=not board['hasVideo'] and not textual, textual=textual)
            ids = []
            for meta, blob, mime in images:
                key = str(meta['id'])
                if key not in index:
                    index[key] = len(uploads)
                    uploads.append(('images', (f'image{len(uploads) + 1}{IMAGE_SUFFIXES[mime]}', blob, mime)))
                    manifest.append(dict(assetId=key, fingerprint=meta['fingerprint'], kind='image', transmission='content',
                                         role='reference'))
                ids.append(key)
            prompts[row['hop']] = (prompt + extra).strip()
            chosen[row['hop']] = ids
            segment = {'duration': row_seconds(row['hop'], board['hasVideo']), 'prompt': prompts[row['hop']]}
            if not textual:
                segment['images'] = [index[key] for key in ids]
            segments.append(segment)
        if len(uploads) > JOB_IMAGES:
            raise _board_error(f'一条长视频最多使用 {JOB_IMAGES} 张不同的分镜图。')
        return dict(storyboard={'type': 'segments', 'segments': segments}, opening=None,
                    files=files + uploads, uploads=uploads, imageIds=list(index), prompts=prompts,
                    images=None if textual else chosen, references=manifest, hasVideo=board['hasVideo'])

    @staticmethod
    def form(task, prepared):
        params = task['parameters']
        ratio = params.get('aspect_ratio', 'auto')
        if ratio != 'auto' and ratio not in H3_LONG_VIDEO_RATIOS:
            raise ProjectError('H3 长视频续写不支持所选画幅比例。', 422, code='h3_long_video_output')
        board = prepared['storyboard']
        rows = params.get('board')
        fields = {'storyboard': json.dumps(board, ensure_ascii=False), 'duration': '0' if rows else f'{float(params["duration"]):g}',
                  'seed': str(int(params['seed'])), 'aspect_ratio': ratio, 'slice_ref': 'true', 'auto_reroll': 'true',
                  'break_cuts': 'off' if rows else 'storyboard' if board['type'] == 'storyboard' else 'auto' if prepared['hasVideo'] else 'off'}
        if rows:
            # Each row is one hop only while the service keeps the whole video one shot.
            fields['id'] = rows['job']
        if prepared['opening']:
            fields['opening'] = prepared['opening']
        return fields, prepared['files']

    @staticmethod
    def _job_id(value, stage):
        if not isinstance(value, str) or not JOB_ID.fullmatch(value):
            raise protocol_failure(stage)
        return value

    @staticmethod
    def _base(config):
        return config['url'].rstrip('/')

    def _client(self, config, timeout):
        return httpx.AsyncClient(event_hooks=MODEL_HTTP_HOOKS, transport=self.transport, follow_redirects=False,
                                 trust_env=trust_environment(config['url'], config=config), timeout=timeout)

    async def _json(self, client, config, method, suffix, stage, *, missing=False, **kwargs):
        secrets = (config.get('apiKey', ''),)
        async with client.stream(method, self._base(config) + suffix, headers=auth_headers(config), **kwargs) as response:
            if missing and response.status_code == 404:
                return None
            value = json.loads(await bounded(response, stage=stage, secrets=secrets, limit=4 * 1024 * 1024))
        if not isinstance(value, dict):
            raise protocol_failure(stage)
        return value

    @staticmethod
    def _revision(value, stage, *, least=1):
        if isinstance(value, bool) or not isinstance(value, int) or value < least:
            raise protocol_failure(stage)
        return value

    async def _edit(self, client, config, path, body, stage, *, codes=None):
        """POST a hop edit. A 404 or 409 the service explains with a code (any, or one of ``codes``) is a hop-edit failure.

        A regen the service has no route for is one it does not support.
        """
        secrets = (config.get('apiKey', ''),)
        async with client.stream('POST', self._base(config) + path, headers=auth_headers(config), json=body) as response:
            status = response.status_code
            if status == 405 and codes is None:
                raise hop_edit_failure('regen_unsupported', hop=body['hop'], http_status=status, stage=stage)
            if status in {404, 409}:
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 65536:
                        raise protocol_failure(stage)
                try:
                    value = json.loads(data)
                except (ValueError, UnicodeError):
                    value = None
                error = value.get('error') if isinstance(value, dict) else None
                code = error.get('code') if isinstance(error, dict) else None
                if isinstance(code, str) and EDIT_CODE.fullmatch(code) and (codes is None or code in codes):
                    hop = error.get('hop', body['hop'])
                    if not _count(hop):
                        raise protocol_failure(stage)
                    raise hop_edit_failure(code, which=error.get('which'), hop=hop, http_status=status, stage=stage)
                if codes is None:
                    if status == 404 and code is None:
                        raise hop_edit_failure('regen_unsupported', hop=body['hop'], http_status=status, stage=stage)
                    raise protocol_failure(stage)
                raise provider_failure(value, stage=stage, headers=response.headers, http_status=status, secrets=secrets)
            if status == 400 and codes is None:
                raise protocol_failure(stage)
            value = json.loads(await bounded(response, stage=stage, secrets=secrets, limit=4 * 1024 * 1024))
        if not isinstance(value, dict):
            raise protocol_failure(stage)
        return value

    async def _reroll(self, client, config, task, board, stage):
        """Re-roll the board's service job from a hop with the rows' current prompts and images, or regenerate just that hop."""
        prepared = await asyncio.to_thread(self.prepare_inputs, task['projectId'], task, config)
        base = self._job_id(board['job'], stage)
        suffix = '/api/jobs/' + quote(base, safe='')
        indexes = {}
        if prepared['uploads']:
            value = await self._json(client, config, 'POST', suffix + '/images', stage, files=prepared['uploads'])
            received = value.get('indices')
            if (value.get('id') != base or not isinstance(received, list) or len(received) != len(prepared['uploads'])
                    or any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in received)):
                raise protocol_failure(stage)
            indexes = dict(zip(prepared['imageIds'], received))
        hop, chosen = board['fromHop'], prepared['images']
        if board.get('scope') == 'hop':
            body = {'hop': hop, 'key': board['key'], 'prompt': prepared['prompts'][hop], 'seed': board.get('seedMode', 'new')}
            if chosen is not None:
                body['images'] = [indexes[key] for key in chosen[hop]]
            value = await self._edit(client, config, suffix + '/regen', body, stage)
            if value.get('id') != base or value.get('from_hop') != hop or value.get('to_hop') != hop:
                raise protocol_failure(stage)
        else:
            body = {'hop': hop, 'key': board['key'],
                    'prompts': {str(row): prompt for row, prompt in prepared['prompts'].items()}}
            if chosen is not None:
                body['images'] = {str(row): [indexes[key] for key in ids] for row, ids in chosen.items()}
            value = await self._edit(client, config, suffix + '/reroll', body, stage, codes={'not_found'})
            if value.get('id') != base or value.get('from_hop') != hop:
                raise protocol_failure(stage)
        return attempt_id(base, self._revision(value.get('revision'), stage, least=2))

    @staticmethod
    def _edit_failure(job, key):
        """The failure the service recorded for the hop edit a key submitted, unless it was cancelled."""
        record = next((item for item in job.get('rerolls') or [] if isinstance(item, dict) and key and item.get('key') == key), None)
        error = record.get('error') if record else None
        code = error.get('code') if isinstance(error, dict) else None
        if not isinstance(code, str) or not EDIT_CODE.fullmatch(code) or code == 'cancelled':
            return None
        return hop_edit_failure(code, which=error.get('which'), hop=error['hop'] if _count(error.get('hop')) else None,
                                http_status=200, stage='poll')

    async def generate(self, config, task, submitted, *, result_ready=None):
        params = task['parameters']
        if 'hop' in params:
            return await self._follow(config, task, submitted)
        board = params.get('board')
        stage = 'submit'
        try:
            self.validate(task['kind'], config)
            async with self._client(config, httpx.Timeout(600, connect=15)) as client:
                external_id = task.get('externalTaskId')
                if not external_id:
                    if board and not board['create']:
                        external_id = await self._reroll(client, config, task, board, stage)
                    else:
                        prepared = await asyncio.to_thread(self.prepare_inputs, task['projectId'], task, config)
                        fields, files = self.form(task, prepared)
                        value = await self._json(client, config, 'POST', '/api/jobs', stage, data=fields, files=files)
                        external_id = self._job_id(value.get('id'), stage)
                        if board and external_id != board['job']:
                            raise protocol_failure(stage)
                    await submitted(external_id)
                stage = 'poll'
                try:
                    base, revision, hop = service_attempt(external_id)
                except ProjectError:
                    raise protocol_failure(stage) from None
                if hop is not None:
                    raise protocol_failure(stage)
                revision = revision or 1
                suffix = '/api/jobs/' + quote(base, safe='')
                while True:
                    job = await self._retry_read(lambda: self._json(client, config, 'GET', suffix, stage))
                    current, status = self._revision(job.get('revision'), stage, least=revision), job.get('status')
                    if job.get('id', base) != base:
                        raise protocol_failure(stage)
                    if current > revision or status == 'completed':
                        # A later re-roll can only start after this revision finished, so its file stays.
                        final = f'final_v{revision}.mp4'
                        if current == revision and job.get('final') != final:
                            raise protocol_failure(stage)
                        if board:
                            task['providerFacts'] = {'h3LongVideo': dict(
                                revision=revision, scope=run_scope(params), hop=board['fromHop'],
                                **_revision_facts(job, revision))}
                        url = self._base(config) + suffix + '/file/' + final
                        if result_ready:
                            await result_ready('mp4', url)
                        stage = 'download'
                        return await self.resume_result(config, 'mp4', url)
                    if status in {'failed', 'cancelled'}:
                        failure = self._edit_failure(job, board['key']) if board and status == 'failed' else None
                        if failure is not None:
                            raise failure
                        raise provider_failure({'status': status, 'id': external_id}, stage=stage, http_status=200,
                                               secrets=(config.get('apiKey', ''),), expected_task_id=external_id)
                    if status not in ACTIVE:
                        raise protocol_failure(stage)
                    await asyncio.sleep(self.poll_interval)
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    def _lead_stopped(self, task, lead_id):
        """The lead task when it stopped before submitting its service job, otherwise None."""
        lead = self.store.generation_task(task['projectId'], lead_id)
        return lead if lead['status'] in {'failed', 'cancelled', 'interrupted'} and not lead.get('externalTaskId') else None

    async def _follow(self, config, task, submitted):
        """Wait for one hop of the lead's revision and deliver the clip the service kept for it."""
        hop = task['parameters']['hop']
        base, index, key = self._job_id(hop['job'], 'poll'), hop['index'], hop.get('key')
        stage = 'poll'
        revision = None
        if task.get('externalTaskId'):
            try:
                base, revision, attempt_hop = service_attempt(task['externalTaskId'])
            except ProjectError:
                raise protocol_failure(stage) from None
            if attempt_hop != index:
                raise protocol_failure(stage)
            revision = revision or 1
        elif not key:
            revision = 1
            await submitted(attempt_id(base, revision, index))
        suffix = '/api/jobs/' + quote(base, safe='')
        started = time.monotonic()
        try:
            async with self._client(config, httpx.Timeout(600, connect=15)) as client:
                while True:
                    job = await self._retry_read(lambda: self._json(client, config, 'GET', suffix, stage, missing=True))
                    if job is not None and job.get('id', base) != base:
                        raise protocol_failure(stage)
                    if revision is None and job is not None:
                        found = [item.get('revision') for item in job.get('rerolls') or [] if item.get('key') == key]
                        if found:
                            revision = self._revision(found[0], stage, least=2)
                            await submitted(attempt_id(base, revision, index))
                    if job is None or revision is None:
                        lead = await asyncio.to_thread(self._lead_stopped, task, hop['lead'])
                        if lead is not None:
                            details = lead.get('errorDetails') or {}
                            if str(details.get('providerCode') or '').startswith('h3_hop_edit_'):
                                raise GenerationError(GenerationFailure.model_validate(details), status=409)
                            raise _board_error('整条长视频没有提交成功，这一跳未生成；请处理成片节点的任务后重新生成。', 409)
                        if time.monotonic() - started > FOLLOW_GRACE_SECONDS:
                            raise _board_error('长时间未等到长视频任务提交，这一跳已停止等待。', 504)
                        await asyncio.sleep(self.poll_interval)
                        continue
                    current = self._revision(job.get('revision'), stage, least=revision)
                    slots = job.get('hops')
                    if not isinstance(slots, list) or not 0 <= index < len(slots) or not isinstance(slots[index], dict):
                        raise protocol_failure(stage)
                    chosen = (slots[index].get('done') or {}).get(str(revision))
                    if chosen is not None:
                        attempt = self._revision(chosen, stage, least=0)
                        task['providerFacts'] = {'h3LongVideo': self._hop_facts(task, job, revision, index, attempt)}
                        stage = 'download'
                        return 'mp4', await self._hop_clip(client, config, suffix, index, attempt)
                    status = job.get('status') if current == revision else 'failed'
                    if status in {'failed', 'cancelled'}:
                        failure = self._edit_failure(job, key) if status == 'failed' else None
                        if failure is not None:
                            raise failure
                        raise provider_failure({'status': status, 'id': base}, stage=stage, http_status=200,
                                               secrets=(config.get('apiKey', ''),), expected_task_id=base)
                    await asyncio.sleep(self.poll_interval)
        except httpx.TimeoutException:
            raise transport_failure(stage, timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure(stage) from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise protocol_failure(stage) from None

    @staticmethod
    def _hop_facts(task, job, revision, index, attempt):
        """Which try a row's hop is in a revision, and its seams once the service spliced that revision."""
        facts = {'revision': revision, 'scope': run_scope(task['parameters']), 'hop': index, 'try': attempt}
        recorded = _revision_facts(job, revision)
        if recorded:
            seams = recorded['seams'] or ()
            lock = recorded['tailLock']
            facts.update(head=next((seam for seam in seams if seam['hop'] == index), None),
                         tail=next((seam for seam in seams if seam['hop'] == index + 1), None),
                         tailLock=lock if lock and lock['hop'] == index else None)
        return facts

    async def _hop_clip(self, client, config, suffix, index, attempt):
        # The service keeps each try lossless and serves an H.264 copy for viewing.
        async with client.stream('GET', self._base(config) + suffix + f'/hops/{index}/preview', params={'r': attempt},
                                 headers=auth_headers(config)) as response:
            return await bounded(response, stage='download', secrets=(config.get('apiKey', ''),),
                                 limit=H3_LONG_VIDEO_RESULT_BYTES)

    async def resume_result(self, config, suffix, url):
        # The final file comes from the configured service itself, never another host.
        if not isinstance(url, str) or urlsplit(url).netloc != urlsplit(config['url']).netloc:
            raise protocol_failure('download')
        try:
            async with self._client(config, httpx.Timeout(240, connect=15)) as client:
                async with client.stream('GET', url, headers=auth_headers(config)) as response:
                    return suffix, await bounded(response, stage='download', secrets=(config.get('apiKey', ''),),
                                                 limit=H3_LONG_VIDEO_RESULT_BYTES)
        except httpx.TimeoutException:
            raise transport_failure('download', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('download') from None

    async def cancel(self, config, external_id):
        try:
            base, _, hop = service_attempt(external_id)
        except ProjectError:
            raise protocol_failure('cancel') from None
        if hop is not None:
            return  # A row job only waits for its hop; the board's job owns the service job.
        try:
            async with self._client(config, 15) as client:
                async with client.stream('POST', self._base(config) + '/api/jobs/' + quote(base, safe='') + '/cancel',
                                         headers=auth_headers(config)) as response:
                    await checked(response, stage='cancel', secrets=(config.get('apiKey', ''),))
        except httpx.TimeoutException:
            raise transport_failure('cancel', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('cancel') from None
