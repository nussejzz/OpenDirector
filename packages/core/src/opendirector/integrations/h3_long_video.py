"""Self-hosted H3 long-video continuation jobs.

The service plans a chain of MiniMax-H3 Ref2VA hops from a storyboard, runs
them one at a time, splices them once and serves the final MP4. OpenDirector
submits one job, polls it by its durable ID and downloads that final file
from the configured service only.
"""
import asyncio
import json
import re
from urllib.parse import quote, urlsplit

import httpx

from opendirector.domain.h3_long_video import (H3_LONG_VIDEO_RATIOS, H3_LONG_VIDEO_RESULT_BYTES, h3_long_video_capabilities,
                                               parse_storyboard)
from opendirector.domain.projects import ProjectError
from opendirector.integrations.fasth3 import reference_tags
from opendirector.integrations.generation_errors import checked, protocol_failure, provider_failure, transport_failure
from opendirector.integrations.http_settings import MODEL_HTTP_HOOKS, auth_headers, trust_environment
from opendirector.integrations.reference_inputs import image_type, reference_text, references
from opendirector.integrations.volcengine import VolcengineGeneration, bounded
from opendirector.media.probe import require_ffprobe

JOB_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}')
IMAGE_SUFFIXES = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/webp': '.webp'}
LIMITS = {'image': 9, 'video': 1, 'audio': 3}
ACTIVE = {'queued', 'running', 'splicing'}


def _inputs_error(message):
    return ProjectError(message, 422, code='h3_long_video_inputs')


class H3LongVideoGeneration(VolcengineGeneration):
    def validate(self, kind, config):
        if kind != 'video':
            raise ProjectError('H3 长视频续写服务只用于视频生成。', 422, code='h3_long_video_model')
        h3_long_video_capabilities(config['modelId'])
        require_ffprobe()

    def prepare_inputs(self, project_id, task, config, *, complete=True):
        self.validate(task['kind'], config)
        if task.get('videoMode', 'reference') != 'reference':
            raise _inputs_error('H3 长视频续写只支持参考模式：用图片、视频或音频作参考。')
        files, sources, manifest, context = [], [], [], []
        counts = dict.fromkeys(LIMITS, 0)
        for blob, meta, kind in references(self.store, project_id, task['referenceIds']):
            entry = dict(assetId=str(meta['id']), fingerprint=meta['fingerprint'], kind=kind, transmission='content')
            if kind == 'text':
                context.append(reference_text(blob))
                manifest.append({**entry, 'role': 'text'})
                continue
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
        if complete and not counts['image'] and not counts['video']:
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
                raise ProjectError('带时间的分镜只用于参考视频改风格；只用图片时请用 segments 分段。', 422,
                                   code='h3_long_video_storyboard')
            if context:
                raise ProjectError('带时间的分镜不能再附加文本参考，请把文字写进分镜。', 422, code='h3_long_video_storyboard')
        return dict(profile='h3-long-video', storyboard=board, opening=opening, files=files, references=manifest,
                    hasVideo=bool(counts['video']))

    @staticmethod
    def form(task, prepared):
        params = task['parameters']
        ratio = params.get('aspect_ratio', 'auto')
        if ratio != 'auto' and ratio not in H3_LONG_VIDEO_RATIOS:
            raise ProjectError('H3 长视频续写不支持所选画幅比例。', 422, code='h3_long_video_output')
        board = prepared['storyboard']
        fields = {'storyboard': json.dumps(board, ensure_ascii=False), 'duration': f'{float(params["duration"]):g}',
                  'seed': str(int(params['seed'])), 'aspect_ratio': ratio, 'slice_ref': 'true', 'auto_reroll': 'true',
                  'break_cuts': 'storyboard' if board['type'] == 'storyboard' else 'auto' if prepared['hasVideo'] else 'off'}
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

    async def _json(self, client, config, method, suffix, stage, **kwargs):
        secrets = (config.get('apiKey', ''),)
        async with client.stream(method, self._base(config) + suffix, headers=auth_headers(config), **kwargs) as response:
            value = json.loads(await bounded(response, stage=stage, secrets=secrets, limit=4 * 1024 * 1024))
        if not isinstance(value, dict):
            raise protocol_failure(stage)
        return value

    async def generate(self, config, task, submitted, *, result_ready=None):
        stage = 'submit'
        try:
            self.validate(task['kind'], config)
            async with self._client(config, httpx.Timeout(600, connect=15)) as client:
                external_id = task.get('externalTaskId')
                if not external_id:
                    prepared = await asyncio.to_thread(self.prepare_inputs, task['projectId'], task, config)
                    fields, files = self.form(task, prepared)
                    value = await self._json(client, config, 'POST', '/api/jobs', stage, data=fields, files=files)
                    external_id = self._job_id(value.get('id'), stage)
                    await submitted(external_id)
                stage = 'poll'
                self._job_id(external_id, stage)
                suffix = '/api/jobs/' + quote(external_id, safe='')
                while True:
                    job = await self._retry_read(lambda: self._json(client, config, 'GET', suffix, stage))
                    status = job.get('status')
                    if job.get('id', external_id) != external_id:
                        raise protocol_failure(stage)
                    if status == 'completed':
                        final = job.get('final')
                        if not isinstance(final, str) or not re.fullmatch(r'final_v\d{1,6}\.mp4', final):
                            raise protocol_failure(stage)
                        url = self._base(config) + suffix + '/file/' + final
                        if result_ready:
                            await result_ready('mp4', url)
                        stage = 'download'
                        return await self.resume_result(config, 'mp4', url)
                    if status in {'failed', 'cancelled'}:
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
        self._job_id(external_id, 'cancel')
        try:
            async with self._client(config, 15) as client:
                async with client.stream('POST', self._base(config) + '/api/jobs/' + quote(external_id, safe='') + '/cancel',
                                         headers=auth_headers(config)) as response:
                    await checked(response, stage='cancel', secrets=(config.get('apiKey', ''),))
        except httpx.TimeoutException:
            raise transport_failure('cancel', timeout=True) from None
        except httpx.HTTPError:
            raise transport_failure('cancel') from None
