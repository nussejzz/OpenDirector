"""H3 long-video continuation service: rules, storyboards, wire contract and durable jobs; all HTTP is mocked."""
from email.parser import BytesParser
from email.policy import HTTP
from io import BytesIO
import json
from urllib.parse import parse_qs
import subprocess
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from opendirector.application.creation_generation import CreationGeneration
from opendirector.application.creation_tool_assets import CreationToolAssets
from opendirector.domain.generation import GenerationError
from opendirector.domain.assets import MAX_ASSET_BYTES, generation_result_bytes
from opendirector.domain.h3_long_video import (H3_LONG_VIDEO_DURATION_STOPS, H3_LONG_VIDEO_RESULT_BYTES, H3_LONG_VIDEO_SEED_LIMIT,
                                               h3_long_video_parameters, parse_storyboard, storyboard_text)
from opendirector.infrastructure.generation_results import GenerationResults
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.h3_long_video import H3LongVideoGeneration
from opendirector.integrations.model_capabilities import read_service_models
from opendirector.integrations.providers import GenerationProviders
from generation_helpers import command, new_project, prepared, settled


pytestmark = pytest.mark.cpu

BASE = 'http://127.0.0.1:7860'
CONFIG = dict(kind='video', modelId='ref2va-long', protocol='h3_long_video', url=BASE, apiKey='',
              authMode='none', connectionType='self_hosted')


@pytest.fixture
def anyio_backend():
    return 'asyncio'


def saved(configs):
    return configs.save('video', BASE, 'ref2va-long', '', connection_type='self_hosted', protocol='h3_long_video')


def task(**changes):
    return {**dict(id=str(uuid4()), kind='video', projectId=str(uuid4()), prompt='<Picture 1> 中的柴犬在夜市煮面',
                   referenceIds=[], videoMode='reference', parameters=dict(duration=30, aspect_ratio='16:9', seed=7)),
            **changes}


def form_parts(request):
    message = BytesParser(policy=HTTP).parsebytes(
        b'Content-Type: ' + request.headers['content-type'].encode() + b'\r\n\r\n' + request.content)
    return [(part.get_param('name', header='content-disposition'), part.get_filename(), part.get_payload(decode=True))
            for part in message.iter_parts()]


@pytest.fixture(scope='module')
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp('h3long') / 'clip.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=green:s=320x180:r=24', '-f', 'lavfi',
                    '-i', 'sine=frequency=440', '-t', '3', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac',
                    '-shortest', str(path)], check=True)
    return path.read_bytes()


@pytest.fixture
def media(tmp_path, clip):
    project = new_project(tmp_path)
    projects, pid, session = project
    tools = CreationToolAssets(projects)
    assets = {}
    for name, fmt in [('dog.png', 'PNG'), ('stall.jpg', 'JPEG')]:
        output = BytesIO()
        Image.new('RGB', (640, 360), 'red').save(output, fmt)
        assets[name] = tools.import_file(str(pid), str(uuid4()), name, output.getvalue(), session)
    assets['dance.mp4'] = tools.import_file(str(pid), str(uuid4()), 'dance.mp4', clip, session)
    return project, CreationGeneration(projects, ModelConfigs(tmp_path)).store, assets


def test_model_configuration_and_service_limits(tmp_path):
    configs = ModelConfigs(tmp_path)
    rules = saved(configs)['inputRules']
    assert rules['profile'] == 'h3-long-video' and rules['videoModes'] == ['reference']
    assert (rules['maxImages'], rules['maxVideos'], rules['maxAudios']) == (9, 1, 3)
    assert rules['referenceMediaMinSeconds'] == 2 and rules['referenceMediaSeconds'] == 300
    assert rules['aspectRatios'] == ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9']
    assert rules['outputResolutions'] == ['768P'] and rules['generateAudioOptions'] == [True]
    caps = rules['videoCapabilities']
    assert rules['fractionalDuration'] and caps['defaultDuration'] == 30
    assert caps['outputs'][0]['durations'] == list(H3_LONG_VIDEO_DURATION_STOPS) and H3_LONG_VIDEO_DURATION_STOPS[-1] == 300
    with pytest.raises(ProjectError):
        configs.save('video', BASE, 'ref2va', '', connection_type='self_hosted', protocol='h3_long_video')
    for outputs in ([{'resolution': '1080P', 'durations': [10]}], [{'resolution': '768P', 'durations': [3]}],
                    [{'resolution': '768P', 'durations': [301]}]):
        with pytest.raises(ProjectError):
            configs.save('video', BASE, 'ref2va-long', '', connection_type='self_hosted', protocol='h3_long_video',
                         video_capabilities={'outputs': outputs, 'defaultResolution': outputs[0]['resolution'],
                                             'defaultDuration': outputs[0]['durations'][0]})


@pytest.mark.anyio
async def test_model_catalog_is_declared_without_a_request():
    models = await read_service_models(CONFIG, httpx.MockTransport(lambda _: pytest.fail('No catalog request expected')))
    assert [m['id'] for m in models] == ['ref2va-long', 't2va-long']
    assert [m['videoCapabilities']['outputs'][0]['durations'][0] for m in models] == [4, 5]


def single(prompt):
    return dict(storyboard={'type': 'single', 'prompt': prompt}, opening=None, total=None, seed=None, aspectRatio=None)


@pytest.mark.parametrize('prompt', ['夜市里一只柴犬在煮面', '{"detailed_description": "柴犬", "camera": "俯拍"}',
                                    '{not json', '{"type": "unknown", "prompt": "x"}', '[1, 2]'])
def test_any_other_prompt_is_one_prompt_sent_unchanged(prompt):
    assert parse_storyboard(f'  {prompt}\n') == single(prompt)


def test_storyboards_set_their_own_length():
    segments = json.dumps({'type': 'segments', 'opening': ' 第一帧：摊位全景 ',
                           'segments': [{'duration': 10, 'prompt': '点单'}, {'duration': 12.5, 'prompt': '下锅'}]})
    assert parse_storyboard(segments) == dict(
        storyboard={'type': 'segments', 'segments': [{'duration': 10.0, 'prompt': '点单'}, {'duration': 12.5, 'prompt': '下锅'}]},
        opening='第一帧：摊位全景', total=22.5, seed=None, aspectRatio=None)
    scene = {'summary': 'the stall', 'shot': 'a', 'sound': 'market'}
    board = {'style': 'night market', 'scenes': [{'t0': 0, 't1': 14, **scene}, {'t0': 14, 't1': 31.5, **scene}]}
    assert parse_storyboard(json.dumps({'type': 'storyboard', 'storyboard': board})) == dict(
        storyboard={'type': 'storyboard', 'storyboard': board}, opening=None, total=31.5, seed=None, aspectRatio=None)
    assert parse_storyboard('{"type": "single", "prompt": " 一段 "}') == single('一段')


def test_the_service_request_form_is_read_whole():
    # The form the service page submits, as an agent or a user pastes it.
    request = {'storyboard': {'type': 'segments', 'segments': [{'duration': 277 / 24, 'prompt': '开场'},
                                                               {'duration': 255 / 24, 'prompt': '下锅'}]},
               'duration': 0, 'seed': 3, 'aspect_ratio': '16:9', 'opening': ''}
    value = parse_storyboard(json.dumps(request, ensure_ascii=False))
    assert value['storyboard']['type'] == 'segments' and len(value['storyboard']['segments']) == 2
    assert value['total'] == pytest.approx(532 / 24)
    assert (value['seed'], value['aspectRatio'], value['opening']) == (3, '16:9', None)
    params = h3_long_video_parameters(CONFIG, {'durationSeconds': 60, 'aspectRatio': '9:16'}, json.dumps(request), 999)
    assert params == dict(duration=pytest.approx(532 / 24), aspect_ratio='16:9', resolution='768P', seed=3,
                          storyboard_type='segments')
    plain = {'storyboard': {'type': 'single', 'prompt': '柴犬煮面'}, 'duration': 45, 'opening': '第一帧：摊位'}
    assert parse_storyboard(json.dumps(plain)) == dict(storyboard={'type': 'single', 'prompt': '柴犬煮面'},
                                                       opening='第一帧：摊位', total=45.0, seed=None, aspectRatio=None)
    unset = {'storyboard': {'type': 'single', 'prompt': '柴犬'}, 'seed': None, 'aspect_ratio': '', 'duration': None}
    assert parse_storyboard(json.dumps(unset)) == single('柴犬')


@pytest.mark.parametrize('value', [
    {'type': 'segments', 'segments': []},
    {'type': 'segments', 'segments': [{'duration': 0, 'prompt': 'a'}]},
    {'type': 'segments', 'segments': [{'duration': True, 'prompt': 'a'}]},
    {'type': 'segments', 'segments': [{'duration': 5, 'prompt': ' '}]},
    {'type': 'storyboard', 'storyboard': {'scenes': [{'t0': 3, 't1': 3}]}},
    {'type': 'single', 'prompt': ''},
    {'type': 'single', 'prompt': 'a', 'opening': 3},
    {'segments': [{'duration': 5, 'prompt': 'a'}]},
    {'storyboard': {'segments': [{'duration': 5, 'prompt': 'a'}]}},
    {'storyboard': {'type': 'segments', 'segments': [{'duration': 5, 'prompt': 'a'}]}, 'seed': 2**30},
    {'storyboard': {'type': 'segments', 'segments': [{'duration': 5, 'prompt': 'a'}]}, 'seed': 3.5},
    {'storyboard': {'type': 'segments', 'segments': [{'duration': 5, 'prompt': 'a'}]}, 'duration': -1},
])
def test_malformed_storyboards_are_rejected(value):
    with pytest.raises(ProjectError) as error:
        parse_storyboard(json.dumps(value))
    assert error.value.code == 'h3_long_video_storyboard'


def test_storyboard_shaped_text_is_never_sent_as_one_prompt():
    broken = '{"storyboard": {"type": "segments", "segments": [{"duration": 10, "prompt": "开场"}'
    with pytest.raises(ProjectError) as error:
        parse_storyboard(broken)
    assert error.value.code == 'h3_long_video_storyboard'
    with pytest.raises(ProjectError) as error:
        parse_storyboard(json.dumps({'storyboard': {'type': 'segments', 'segments': [{'duration': 5, 'prompt': 'a'}]},
                                     'aspect_ratio': '2:1'}))
    assert error.value.code == 'h3_long_video_output'


def test_storyboard_text_parses_the_same_before_and_after_reference_rendering():
    content = [{'type': 'text', 'text': '{"type": "segments", "segments": [{"duration": 6, "prompt": "'},
               {'type': 'reference', 'assetId': 'a', 'name': '柴犬 "主角"'}, {'type': 'text', 'text': ' 煮面"}]}'}]
    value = parse_storyboard(storyboard_text('', content))
    assert value['storyboard']['type'] == 'segments' and value['total'] == 6


def test_a_whole_job_still_starts_at_five_seconds():
    # One continuation hop with a reference video is 4.25 s, so capabilities reach 4 s; a job does not.
    with pytest.raises(ProjectError) as raised:
        h3_long_video_parameters(CONFIG, {'videoMode': 'reference', 'durationSeconds': 4.5}, '跳舞', 1)
    assert raised.value.code == 'h3_long_video_output'


def test_parameters_fix_length_ratio_and_a_service_seed():
    value = h3_long_video_parameters(CONFIG, {'durationSeconds': 45, 'aspectRatio': '9:16'}, '柴犬', 2**31 - 1)
    assert value == dict(duration=45, aspect_ratio='9:16', resolution='768P', seed=(2**31 - 1) % H3_LONG_VIDEO_SEED_LIMIT,
                         storyboard_type='single')
    assert h3_long_video_parameters(CONFIG, {}, '柴犬', 3)['duration'] == 30
    assert h3_long_video_parameters(CONFIG, {'aspectRatio': 'adaptive'}, '柴犬', 3)['aspect_ratio'] == 'auto'
    segments = json.dumps({'type': 'segments', 'segments': [{'duration': 20, 'prompt': 'a'}, {'duration': 20, 'prompt': 'b'}]})
    assert h3_long_video_parameters(CONFIG, {'durationSeconds': 10}, segments, 3)['duration'] == 40
    for seconds in (300, 187.5, 61):
        assert h3_long_video_parameters(CONFIG, {'durationSeconds': seconds}, '柴犬', 3)['duration'] == seconds


@pytest.mark.parametrize('intent, prompt, code', [
    ({'durationSeconds': 301}, '柴犬', 'h3_long_video_output'),
    ({'durationSeconds': 4}, '柴犬', 'h3_long_video_output'),
    ({}, json.dumps({'type': 'segments', 'segments': [{'duration': 160, 'prompt': 'a'}] * 2}), 'h3_long_video_output'),
    ({'aspectRatio': '2:1'}, '柴犬', 'h3_long_video_output'),
    ({'resolution': '480P'}, '柴犬', 'h3_long_video_output'),
    ({'videoMode': 'first_frame'}, '柴犬', 'h3_long_video_inputs'),
])
def test_unsupported_intents_are_rejected(intent, prompt, code):
    with pytest.raises(ProjectError) as error:
        h3_long_video_parameters(CONFIG, intent, prompt, 1)
    assert error.value.code == code


def test_references_upload_in_service_fields_with_h3_tags(media):
    project, store, assets = media
    ids = [assets[name]['id'] for name in ('dance.mp4', 'dog.png', 'stall.jpg')]
    adapter = H3LongVideoGeneration(store)
    plain = adapter.prepare_inputs(str(project[1]), task(projectId=str(project[1]), referenceIds=ids,
                                                         prompt='<Picture 1> 跟着 <Video 1> 跳舞'), CONFIG)
    assert plain['hasVideo'] and plain['storyboard']['type'] == 'single'
    # The video carries a soundtrack, so it is <Audio 1>; unmentioned references are named.
    assert plain['storyboard']['prompt'] == '<Picture 1> 跟着 <Video 1> 跳舞\nstall.jpg：<Picture 2>'
    assert [(field, name, mime) for field, (name, _, mime) in plain['files']] == [
        ('video', 'dance.mp4', 'video/mp4'), ('images', 'image1.png', 'image/png'), ('images', 'image2.jpg', 'image/jpeg')]
    assert plain['files'][1][1][1] == store.asset(str(project[1]), assets['dog.png']['id'])[0]
    segments = json.dumps({'type': 'segments', 'segments': [{'duration': 6, 'prompt': '起势'}, {'duration': 6, 'prompt': '转身'}]})
    board = adapter.prepare_inputs(str(project[1]), task(projectId=str(project[1]), referenceIds=ids[1:], prompt=segments),
                                   CONFIG)['storyboard']
    assert [item['prompt'] for item in board['segments']] == [
        f'{text}\ndog.png：<Picture 1>\nstall.jpg：<Picture 2>' for text in ('起势', '转身')]
    chips = [{'type': 'reference', 'assetId': assets['stall.jpg']['id'], 'name': 'stall'}, {'type': 'text', 'text': ' 夜景'}]
    positioned = adapter.prepare_inputs(str(project[1]), task(projectId=str(project[1]), referenceIds=ids[1:],
                                                              promptContent=chips), CONFIG)
    assert positioned['storyboard']['prompt'] == '<Picture 2> 夜景'


@pytest.mark.parametrize('names, message', [((), '至少一张'), (('dance.mp4', 'dance.mp4'), '最多')])
def test_reference_sets_the_service_cannot_run_are_rejected(media, names, message):
    project, store, assets = media
    ids = [assets[name]['id'] for name in names]
    if len(ids) == 2:
        duplicate = CreationToolAssets(project[0]).import_file(str(project[1]), str(uuid4()), 'b.mp4',
                                                               store.asset(str(project[1]), ids[0])[0], project[2])
        ids[1] = duplicate['id']
    with pytest.raises(ProjectError) as error:
        H3LongVideoGeneration(store).prepare_inputs(str(project[1]), task(projectId=str(project[1]), referenceIds=ids), CONFIG)
    assert error.value.code == 'h3_long_video_inputs' and message in str(error.value)


def job_server(calls, *, final='final_v1.mp4', states=('queued', 'running', 'splicing', 'completed')):
    polls = iter(states)
    def handle(request):
        calls.append(request)
        path = request.url.path
        if request.method == 'POST' and path == '/api/jobs':
            return httpx.Response(202, json={'id': '1130_070000_abcdef', 'job': {}, 'queue_position': 1})
        if request.method == 'GET' and path == '/api/jobs/1130_070000_abcdef':
            status = next(polls)
            return httpx.Response(200, json={'id': '1130_070000_abcdef', 'status': status, 'revision': 1,
                                             **({'final': final} if status == 'completed' else {})})
        if request.method == 'GET' and path == '/api/jobs/1130_070000_abcdef/file/final_v1.mp4':
            return httpx.Response(200, content=b'spliced-video')
        if request.method == 'POST' and path == '/api/jobs/1130_070000_abcdef/cancel':
            return httpx.Response(200, json={'id': '1130_070000_abcdef', 'status': 'cancelled'})
        pytest.fail(f'unexpected request {request.method} {path}')
    return handle


@pytest.mark.anyio
async def test_submit_polls_the_chain_and_downloads_the_splice(media):
    project, store, assets = media
    calls, ids, ready = [], [], []
    async def submitted(value): ids.append(value)
    async def result_ready(suffix, url): ready.append((suffix, url))
    adapter = H3LongVideoGeneration(store, httpx.MockTransport(job_server(calls)), 0, (0,))
    value = task(projectId=str(project[1]), referenceIds=[assets['dog.png']['id']])
    assert await adapter.generate(CONFIG, value, submitted, result_ready=result_ready) == ('mp4', b'spliced-video')
    assert ids == ['1130_070000_abcdef']
    assert ready == [('mp4', BASE + '/api/jobs/1130_070000_abcdef/file/final_v1.mp4')]
    posts = [request for request in calls if request.method == 'POST']
    assert len(posts) == 1
    parts = form_parts(posts[0])
    fields = {name: data.decode() for name, filename, data in parts if filename is None}
    assert json.loads(fields.pop('storyboard')) == {'type': 'single', 'prompt': '<Picture 1> 中的柴犬在夜市煮面'}
    assert fields == {'duration': '30', 'seed': '7', 'aspect_ratio': '16:9', 'slice_ref': 'true',
                      'auto_reroll': 'true', 'break_cuts': 'off'}
    assert [(name, filename) for name, filename, _ in parts if filename] == [('images', 'image1.png')]


@pytest.mark.anyio
async def test_resume_polls_the_saved_job_without_resubmitting():
    calls = []
    async def submitted(_): pytest.fail('Resume must not submit')
    adapter = H3LongVideoGeneration(None, httpx.MockTransport(job_server(calls, states=('running', 'completed'))), 0, (0,))
    assert await adapter.generate(CONFIG, task(externalTaskId='1130_070000_abcdef'), submitted) == ('mp4', b'spliced-video')
    assert not any(request.method == 'POST' for request in calls)


@pytest.mark.anyio
@pytest.mark.parametrize('states, final, provider_status', [
    (('running', 'failed'), None, 'failed'), (('cancelled',), None, 'cancelled'),
    (('mystery',), None, None), (('completed',), '../job.json', None)])
async def test_failed_or_malformed_jobs_keep_their_identity(states, final, provider_status):
    async def submitted(_): pytest.fail('Resume must not submit')
    adapter = H3LongVideoGeneration(None, httpx.MockTransport(job_server([], states=states, final=final)), 0, ())
    with pytest.raises(GenerationError) as error:
        await adapter.generate(CONFIG, task(externalTaskId='1130_070000_abcdef'), submitted)
    assert error.value.details.providerStatus == provider_status


@pytest.mark.anyio
async def test_spliced_videos_beyond_the_shared_result_limit_download():
    body = b'0' * (MAX_ASSET_BYTES + 1)
    adapter = H3LongVideoGeneration(None, httpx.MockTransport(lambda _: httpx.Response(200, content=body)))
    url = BASE + '/api/jobs/1130_070000_abcdef/file/final_v1.mp4'
    assert await adapter.resume_result(CONFIG, 'mp4', url) == ('mp4', body)


def test_only_long_videos_save_results_beyond_the_shared_limit(tmp_path):
    assert generation_result_bytes('h3_long_video') == H3_LONG_VIDEO_RESULT_BYTES > MAX_ASSET_BYTES
    assert generation_result_bytes('vllm_omni') == generation_result_bytes(None) == MAX_ASSET_BYTES
    assert GenerationResults(tmp_path, str(uuid4())).limit == MAX_ASSET_BYTES
    cache = GenerationResults(tmp_path, str(uuid4()), 8)
    cache.save('mp4', b'12345678')
    assert cache.data() == ('mp4', b'12345678')
    with pytest.raises(ProjectError) as error:
        GenerationResults(tmp_path, str(uuid4()), 8).save('mp4', b'123456789')
    assert error.value.status == 413


@pytest.mark.anyio
async def test_results_download_only_from_the_configured_service():
    adapter = H3LongVideoGeneration(None, httpx.MockTransport(lambda _: pytest.fail('No request expected')))
    with pytest.raises(GenerationError) as error:
        await adapter.resume_result(CONFIG, 'mp4', 'http://198.51.100.7:7860/api/jobs/x/file/final_v1.mp4')
    assert error.value.details.stage == 'download'


@pytest.mark.anyio
async def test_cancel_reaches_the_service_job():
    calls = []
    await H3LongVideoGeneration(None, httpx.MockTransport(job_server(calls))).cancel(CONFIG, '1130_070000_abcdef')
    assert [(request.method, request.url.path) for request in calls] == [('POST', '/api/jobs/1130_070000_abcdef/cancel')]
    with pytest.raises(GenerationError):
        await H3LongVideoGeneration(None, httpx.MockTransport(job_server(calls))).cancel(CONFIG, '../other')


@pytest.mark.anyio
async def test_accepted_job_fixes_parameters_and_registers_the_video(media, clip, monkeypatch):
    # Every other protocol keeps the shared limit; shrink it below this clip to
    # prove the runtime saves a long-video result under the protocol's own limit.
    monkeypatch.setattr('opendirector.domain.assets.MAX_ASSET_BYTES', 1024)
    monkeypatch.setattr('opendirector.infrastructure.generation_results.MAX_ASSET_BYTES', 1024)
    assert len(clip) > 1024
    project, _, assets = media
    projects, pid, session = project
    configs = ModelConfigs(projects.local.repository)
    model = saved(configs)
    calls = []
    def handle(request):
        if request.url.path.endswith('/file/final_v1.mp4'):
            calls.append(request)
            return httpx.Response(200, content=clip)
        return job_server(calls, states=('completed',))(request)
    runner = CreationGeneration(projects, configs)
    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(handle), 0, ())
    try:
        value, pinned, private = prepared(runner, project, model, references=[assets['dog.png']['id']],
                                          parameters={'videoMode': 'reference', 'durationSeconds': 187.5, 'aspectRatio': '9:16'})
        assert value['parameters']['duration'] == 187.5 and value['parameters']['aspect_ratio'] == '9:16'
        assert 0 <= value['parameters']['seed'] < H3_LONG_VIDEO_SEED_LIMIT
        runner._launch(value, pinned, private)
        await settled(runner)
        job = projects.snapshot(pid).jobs[-1]
        assert job.status == 'succeeded' and job.externalTaskId == '1130_070000_abcdef'
        assert job.asset is not None and sum(request.method == 'POST' for request in calls) == 1
    finally:
        await runner.close()


@pytest.mark.parametrize('parameters', [{'videoMode': 'first_frame'}, {'videoMode': 'reference', 'durationSeconds': 301}])
def test_unsupported_requests_never_create_a_job(tmp_path, parameters):
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    runner = CreationGeneration(project[0], configs)
    before = project[0].snapshot(project[1])
    try:
        receipt = runner.prepare(command(project, saved(configs), parameters=parameters), session=project[2])
    except ValueError:
        receipt = None
    assert receipt is None or receipt.status == 'rejected'
    assert project[0].snapshot(project[1]).jobs == before.jobs


def test_other_models_keep_the_sixty_second_limit(tmp_path):
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    fast = configs.save('video', 'http://127.0.0.1:8190/v1', 'fasth3-omni', '', connection_type='self_hosted',
                        protocol='vllm_omni', video_adapter='fasth3')
    plain = configs.save('video', 'http://127.0.0.1:8190/v1', 'plain-video', '', connection_type='self_hosted',
                         protocol='vllm_omni', video_adapter='standard')
    assert plain['inputRules'].get('videoCapabilities') is None
    runner = CreationGeneration(project[0], configs)
    for model, mode in ((fast, 'reference'), (plain, 'first_frame')):
        receipt = runner.prepare(command(project, model, parameters={'videoMode': mode, 'durationSeconds': 90}),
                                 session=project[2])
        assert receipt.status == 'rejected' and not project[0].snapshot(project[1]).jobs
    assert '60' in receipt.issues[0].message
    with pytest.raises(ProjectError):
        configs.save('video', 'http://127.0.0.1:8190/v1', 'custom-video', '', connection_type='self_hosted',
                     protocol='vllm_omni', video_adapter='standard', video_capabilities={
                         'outputs': [{'resolution': '720P', 'durations': [90], 'width': 1280, 'height': 720}],
                         'defaultResolution': '720P', 'defaultDuration': 90})


def test_a_pasted_service_request_reaches_the_service_as_segments(media):
    project, store, assets = media
    configs = ModelConfigs(project[0].local.repository)
    model = saved(configs)
    runner = CreationGeneration(project[0], configs)
    request = {'storyboard': {'type': 'segments', 'segments': [
        {'duration': 277 / 24, 'prompt': '[Shot 1] <Picture 1> 中的柴犬接单'},
        {'duration': 255 / 24, 'prompt': '[Shot 1] 柴犬下锅'}]}, 'duration': 0, 'seed': 3, 'aspect_ratio': '16:9', 'opening': ''}
    value, _, _ = prepared(runner, project, model, prompt=json.dumps(request, ensure_ascii=False),
                           references=[assets['dog.png']['id']], parameters={'videoMode': 'reference', 'durationSeconds': 60})
    assert value['parameters']['seed'] == 3 and value['parameters']['aspect_ratio'] == '16:9'
    assert value['parameters']['storyboard_type'] == 'segments'
    assert value['parameters']['duration'] == pytest.approx(532 / 24)
    adapter = H3LongVideoGeneration(store)
    fields, files = adapter.form(value, adapter.prepare_inputs(value['projectId'], value, CONFIG))
    sent = json.loads(fields['storyboard'])
    assert sent['type'] == 'segments' and [item['prompt'] for item in sent['segments']] == [
        '[Shot 1] <Picture 1> 中的柴犬接单', '[Shot 1] 柴犬下锅']
    assert (fields['seed'], fields['aspect_ratio'], fields['break_cuts']) == ('3', '16:9', 'off') and 'opening' not in fields
    assert [name for name, _ in files] == ['images']


T2VA_TIMED = {'style': 'Live-action, cinematic', 'music': 'N/A', 'subjects': {'boy': 'a boy in a navy hoodie'},
              'scenes': [{'t0': 0.0, 't1': 48.0, 'shot': 'a static medium-wide shot of {boy}', 'sound': 'room tone',
                          'events': [{'t': 1.0, 'text': '{boy} slaps clay onto the wheel'}]}]}
REF2VA_TIMED = {'style': 'watercolour', 'style_short': 'watercolour',
                'scenes': [{'t0': 0, 't1': 12, 'subjects': {'girl': 'the girl in <Video 1>'}, 'summary': '{girl} dances',
                            'shot': 'a medium shot of {girl}', 'sound': 'the music of <Video 1>',
                            'events': [{'t': 4.0, 'text': '{girl} spins'}]}]}


@pytest.mark.parametrize('board', [T2VA_TIMED, {**REF2VA_TIMED, 'scenes': [{**REF2VA_TIMED['scenes'][0], 'sound': ''}]},
                                   {**REF2VA_TIMED, 'scenes': [{**REF2VA_TIMED['scenes'][0], 'events': [{'t': 1}]}]}])
def test_timed_storyboards_need_the_scene_texts_the_service_renders(board):
    for prompt in (json.dumps({'type': 'storyboard', 'storyboard': board}), json.dumps(board)):
        with pytest.raises(ProjectError) as error:
            parse_storyboard(prompt)
        assert error.value.code == 'h3_long_video_storyboard'


def test_timed_storyboards_only_restyle_a_reference_video(media):
    project, store, assets = media
    prompt = json.dumps({'type': 'storyboard', 'storyboard': REF2VA_TIMED})
    adapter = H3LongVideoGeneration(store)
    with pytest.raises(ProjectError) as error:
        adapter.prepare_inputs(str(project[1]), task(projectId=str(project[1]), referenceIds=[assets['dog.png']['id']],
                                                     prompt=prompt), CONFIG)
    assert error.value.code == 'h3_long_video_storyboard' and 'segments' in str(error.value)
    prepared = adapter.prepare_inputs(str(project[1]), task(projectId=str(project[1]), prompt=prompt,
                                                            referenceIds=[assets['dance.mp4']['id']]), CONFIG)
    assert prepared['storyboard'] == {'type': 'storyboard', 'storyboard': REF2VA_TIMED}
    assert adapter.form(task(), prepared)[0]['break_cuts'] == 'storyboard'


@pytest.mark.parametrize('seconds, has_video, rejected', [
    (14.3, False, False), (14.4, False, True), (15.0, False, True), (15.1, False, True), (15.2, False, False),
    (15.0, True, False)])
def test_image_only_lengths_the_service_cannot_run_are_rejected(seconds, has_video, rejected):
    run = lambda: h3_long_video_parameters(CONFIG, {'durationSeconds': seconds}, '柴犬', 1, has_video=has_video)
    if rejected:
        with pytest.raises(ProjectError) as error:
            run()
        assert error.value.code == 'h3_long_video_output'
    else:
        assert run()['duration'] == seconds


def test_the_long_video_skill_is_bundled_and_named_by_the_h3_skill():
    from opendirector.application.prompt_optimization import SKILL_COMPANIONS, SKILLS
    from opendirector.installation import builtin_skills
    text = (builtin_skills() / SKILLS['h3-long-video'] / 'SKILL.md').read_text(encoding='utf-8')
    assert text.startswith('---\nname: h3-long-video-storyboard\n') and '11.541666666666666' in text and '10.625' in text
    assert SKILL_COMPANIONS['h3-long-video-storyboard'] == ('h3-official-prompt-optimization',)
    assert 'h3-long-video-storyboard' in (builtin_skills() / 'h3-prompt-optimization' / 'SKILL.md').read_text(encoding='utf-8')


async def edit(status, payload, path='/api/jobs/od_x/regen', codes=None):
    reply = (lambda request: httpx.Response(status, json=payload)) if not isinstance(payload, bytes) else (
        lambda request: httpx.Response(status, content=payload))
    adapter = H3LongVideoGeneration(None, httpx.MockTransport(reply))
    async with adapter._client(CONFIG, 5) as client:
        return await adapter._edit(client, CONFIG, path, {'hop': 1, 'key': 'k'}, 'submit', codes=codes)


@pytest.mark.anyio
@pytest.mark.parametrize('status, error, code, category, text', [
    (409, {'code': 'latents_missing', 'which': 'tail'}, 'h3_hop_edit_latents_missing_tail', 'input', '下一跳的 latent'),
    (409, {'code': 'latents_missing', 'which': 'parent'}, 'h3_hop_edit_latents_missing_parent', 'input', '上一跳的 latent'),
    (409, {'code': 'latents_missing'}, 'h3_hop_edit_latents_missing_server', 'input', '重启过'),
    (409, {'code': 'regen_unsupported'}, 'h3_hop_edit_regen_unsupported', 'input', '暂不支持只重做这一跳'),
    (409, {'code': 'geometry'}, 'h3_hop_edit_geometry', 'input', '跳长度'),
    (409, {'code': 'inconsistent', 'hop': 3}, 'h3_hop_edit_inconsistent', 'input', '第 4 行之后'),
    (409, {'code': 'neighbour_unfinished'}, 'h3_hop_edit_neighbour_unfinished', 'input', '相邻的跳'),
    (409, {'code': 'busy'}, 'h3_hop_edit_busy', 'input', '正在生成'),
    (404, {'code': 'not_found'}, 'h3_hop_edit_not_found', 'input', '没有这条任务'),
    (409, {'code': 'server_error'}, 'h3_hop_edit_server_error', 'provider', '没能完成'),
    (409, {'code': 'something_new'}, 'h3_hop_edit_something_new', 'provider', '没能完成'),
])
async def test_a_refused_hop_edit_names_its_cause(status, error, code, category, text):
    with pytest.raises(GenerationError) as raised:
        await edit(status, {'error': {**error, 'message': 'refused'}})
    details = raised.value.details
    assert (details.providerCode, details.category, details.httpStatus, details.stage) == (code, category, status, 'submit')
    assert text in details.message and details.providerStatus == 'failed' and raised.value.status == 409


@pytest.mark.anyio
@pytest.mark.parametrize('status, payload', [(400, {'error': {'code': 'bad_request', 'message': 'hop out of range'}}),
                                             (409, b'<html>busy</html>'), (409, {'error': {'message': 'no code'}}),
                                             (409, {'error': {'code': 'inconsistent', 'hop': -1}}), (200, [1, 2])])
async def test_a_hop_edit_the_service_cannot_explain_is_a_protocol_failure(status, payload):
    with pytest.raises(GenerationError) as raised:
        await edit(status, payload)
    assert raised.value.details.category == 'submission_unknown' and raised.value.details.providerCode is None


@pytest.mark.anyio
@pytest.mark.parametrize('status, payload', [(405, b'Method Not Allowed'), (404, {'detail': 'Not Found'})])
async def test_a_service_without_regen_does_not_support_a_hop_edit(status, payload):
    with pytest.raises(GenerationError) as raised:
        await edit(status, payload)
    details = raised.value.details
    assert (details.providerCode, details.category, details.httpStatus, details.providerStatus) == (
        'h3_hop_edit_regen_unsupported', 'input', status, 'failed')
    with pytest.raises(GenerationError) as raised:
        await edit(status, payload, '/api/jobs/od_x/reroll', {'not_found'})
    assert raised.value.details.providerCode is None


@pytest.mark.anyio
@pytest.mark.parametrize('later', [False, True])
@pytest.mark.parametrize('error, code, category, text', [
    ({'code': 'latents_missing', 'which': 'parent'}, 'h3_hop_edit_latents_missing_parent', 'input', '上一跳的 latent'),
    ({'code': 'latents_missing'}, 'h3_hop_edit_latents_missing_server', 'input', '重启过'),
    ({'code': 'inconsistent'}, 'h3_hop_edit_inconsistent', 'input', '后面几跳还是旧内容'),
    ({'code': 'inconsistent', 'hop': 2}, 'h3_hop_edit_inconsistent', 'input', '第 3 行之后'),
    ({'code': 'interrupted'}, 'h3_hop_edit_interrupted', 'provider', '没能完成'),
])
async def test_a_row_names_the_hop_edit_failure_the_service_recorded(error, code, category, text, later):
    rerolls = [{'key': 'a' * 32, 'revision': 2, 'hop': 1, 'until': 1, 'mode': 'regen', 'error': {**error, 'message': 'failed'}}]
    job = {'id': 'od_x', 'status': 'failed', 'revision': 2, 'rerolls': rerolls,
           'hops': [{'i': 0, 'done': {'1': 0}}, {'i': 1, 'done': {'1': 0}}, {'i': 2, 'done': {'1': 0}}]}
    if later:
        rerolls.append({'key': 'b' * 32, 'revision': 3, 'hop': 1, 'until': 1, 'mode': 'regen'})
        job.update(status='running', revision=3)
    adapter = H3LongVideoGeneration(None, httpx.MockTransport(lambda request: httpx.Response(200, json=job)))
    task = {'projectId': 'p', 'externalTaskId': 'od_x.r2.h1',
            'parameters': {'hop': {'job': 'od_x', 'index': 1, 'key': 'a' * 32, 'lead': 'l', 'scope': 'hop'}}}
    with pytest.raises(GenerationError) as raised:
        await adapter._follow(CONFIG, task, None)
    details = raised.value.details
    assert (details.providerCode, details.category, details.stage, details.providerStatus) == (code, category, 'poll', 'failed')
    assert text in details.message and ('第' in details.message) == ('hop' in error)


@pytest.mark.anyio
async def test_a_hop_edit_reads_the_accepted_revision_and_a_reroll_maps_only_a_missing_job():
    value = {'id': 'od_x', 'revision': 3, 'from_hop': 1, 'to_hop': 1, 'mode': 'regen', 'tail': True, 'head': True}
    assert await edit(202, value) == value
    with pytest.raises(GenerationError) as raised:
        await edit(404, {'error': {'code': 'not_found', 'message': 'no such job'}}, '/api/jobs/od_x/reroll', {'not_found'})
    assert raised.value.details.providerCode == 'h3_hop_edit_not_found' and raised.value.details.httpStatus == 404
    with pytest.raises(GenerationError) as raised:
        await edit(409, {'error': {'code': 'busy', 'message': 'job is running'}}, '/api/jobs/od_x/reroll', {'not_found'})
    assert not (raised.value.details.providerCode or '').startswith('h3_hop_edit_') and raised.value.details.httpStatus == 409


T2VA_CONFIG = {**CONFIG, 'modelId': 't2va-long'}


def saved_t2va(configs):
    return configs.save('video', BASE, 't2va-long', '', connection_type='self_hosted', protocol='h3_long_video')


def test_the_text_only_model_takes_text_alone_on_three_canvases(tmp_path):
    configs = ModelConfigs(tmp_path)
    rules = saved_t2va(configs)['inputRules']
    assert rules['profile'] == 'h3-long-video-t2va' and rules['videoModes'] == ['reference']
    assert rules['allowedKinds'] == ['text'] and (rules['maxImages'], rules['maxVideos'], rules['maxAudios']) == (0, 0, 0)
    assert rules['aspectRatios'] == ['16:9', '9:16', '1:1']
    assert rules['outputResolutions'] == ['768P'] and rules['fractionalDuration']
    # A text-only job is never shorter than its first hop's five seconds, so no stop reaches below it.
    assert rules['videoCapabilities']['outputs'][0]['durations'] == [s for s in H3_LONG_VIDEO_DURATION_STOPS if s >= 5]
    with pytest.raises(ProjectError) as error:
        configs.save('video', BASE, 't2va-long', '', connection_type='self_hosted', protocol='h3_long_video',
                     video_capabilities={'outputs': [{'resolution': '768P', 'durations': [4]}], 'defaultResolution': '768P',
                                         'defaultDuration': 4})
    assert error.value.code == 'h3_long_video_output'


def test_text_only_parameters_pick_a_canvas_and_keep_the_single_request_lengths():
    value = h3_long_video_parameters(T2VA_CONFIG, {'durationSeconds': 15.0}, '柴犬在夜市煮面', 9)
    # A text-only job has no media to choose a canvas from; a 362-frame job is still one request.
    assert value == dict(duration=15.0, aspect_ratio='16:9', resolution='768P', seed=9, storyboard_type='single')
    assert h3_long_video_parameters(T2VA_CONFIG, {'aspectRatio': '9:16'}, '柴犬', 9)['aspect_ratio'] == '9:16'
    for intent, prompt, code in [
            ({'aspectRatio': '4:3'}, '柴犬', 'h3_long_video_output'),
            ({'durationSeconds': 4.5}, '柴犬', 'h3_long_video_output'),
            ({'videoMode': 'first_frame'}, '柴犬', 'h3_long_video_inputs'),
            ({}, json.dumps({'type': 'storyboard', 'storyboard': REF2VA_TIMED}), 'h3_long_video_storyboard')]:
        with pytest.raises(ProjectError) as error:
            h3_long_video_parameters(T2VA_CONFIG, intent, prompt, 1)
        assert error.value.code == code, intent


def test_a_node_seed_is_fixed_unless_a_pasted_request_names_its_own():
    request = json.dumps({'storyboard': {'type': 'segments', 'segments': [{'duration': 6, 'prompt': 'a'}]}, 'seed': 3})
    for config in (CONFIG, T2VA_CONFIG):
        assert h3_long_video_parameters(config, {'seed': 11602951}, '柴犬', 99)['seed'] == 11602951
        assert h3_long_video_parameters(config, {'seed': 11602951}, request, 99)['seed'] == 3
        assert h3_long_video_parameters(config, {}, '柴犬', 99)['seed'] == 99


def test_only_long_video_models_take_a_fixed_seed(tmp_path):
    project = new_project(tmp_path)
    configs = ModelConfigs(tmp_path)
    runner = CreationGeneration(project[0], configs)
    plain = configs.save('video', 'http://127.0.0.1:8190/v1', 'plain-video', '', connection_type='self_hosted',
                         protocol='vllm_omni', video_adapter='standard')
    receipt = runner.prepare(command(project, plain, parameters={'videoMode': 'first_frame', 'seed': 5}), session=project[2])
    assert receipt.status == 'rejected' and '固定随机种子' in receipt.issues[0].message
    value, _, _ = prepared(runner, project, saved_t2va(configs), parameters={'videoMode': 'reference', 'seed': 5})
    assert value['parameters']['seed'] == 5 and value['parameters']['aspect_ratio'] == '16:9'
    with pytest.raises(ValueError):
        command(project, plain, parameters={'videoMode': 'first_frame', 'seed': H3_LONG_VIDEO_SEED_LIMIT})


def test_text_only_jobs_send_text_and_no_media(media):
    project, store, assets = media
    adapter = H3LongVideoGeneration(store)
    note = CreationToolAssets(project[0]).import_file(str(project[1]), str(uuid4()), 'style.txt', '赛博朋克夜景'.encode(), project[2])
    plain = adapter.prepare_inputs(str(project[1]), task(projectId=str(project[1]), prompt='柴犬在夜市煮面',
                                                         referenceIds=[note['id']]), T2VA_CONFIG)
    assert plain['profile'] == 'h3-long-video-t2va' and plain['files'] == [] and not plain['hasVideo']
    # A text reference joins the prompt; nothing is uploaded.
    assert plain['storyboard'] == {'type': 'single', 'prompt': '柴犬在夜市煮面\n赛博朋克夜景'}
    assert [item['role'] for item in plain['references']] == ['text']
    fields, files = adapter.form(task(parameters=dict(duration=30, aspect_ratio='16:9', seed=7)), plain)
    assert files == [] and fields['aspect_ratio'] == '16:9' and fields['break_cuts'] == 'off'
    for name in ('dog.png', 'dance.mp4'):
        with pytest.raises(ProjectError) as error:
            adapter.prepare_inputs(str(project[1]), task(projectId=str(project[1]), referenceIds=[assets[name]['id']]),
                                   T2VA_CONFIG)
        assert error.value.code == 'h3_long_video_inputs' and '纯文本' in str(error.value)


@pytest.mark.anyio
async def test_a_text_only_job_posts_a_form_without_files(tmp_path):
    calls, ids = [], []
    async def submitted(value): ids.append(value)
    adapter = H3LongVideoGeneration(None, httpx.MockTransport(job_server(calls)), 0, (0,))
    adapter.prepare_inputs = lambda project_id, value, config, **_: dict(
        profile='h3-long-video-t2va', storyboard={'type': 'single', 'prompt': '柴犬'}, opening=None, files=[], references=[],
        hasVideo=False)
    value = task(parameters=dict(duration=15, aspect_ratio='1:1', seed=7))
    assert await adapter.generate(T2VA_CONFIG, value, submitted) == ('mp4', b'spliced-video')
    post = next(request for request in calls if request.method == 'POST')
    # Without files the same fields travel as an ordinary form, which the service reads the same way.
    assert post.headers['content-type'] == 'application/x-www-form-urlencoded'
    fields = {name: value for name, (value,) in parse_qs(post.content.decode(), keep_blank_values=True).items()}
    assert json.loads(fields.pop('storyboard')) == {'type': 'single', 'prompt': '柴犬'}
    assert fields == {'duration': '15', 'seed': '7', 'aspect_ratio': '1:1', 'slice_ref': 'true', 'auto_reroll': 'true',
                      'break_cuts': 'off'}
    assert ids == ['1130_070000_abcdef']


def test_the_text_only_skill_is_bundled_and_named_by_the_h3_skill():
    from opendirector.application.prompt_optimization import BOARD_SKILLS, SKILL_COMPANIONS, SKILLS
    from opendirector.installation import builtin_skills
    name = SKILLS['h3-long-video-t2va']
    text = (builtin_skills() / name / 'SKILL.md').read_text(encoding='utf-8')
    assert text.startswith(f'---\nname: {name}\n') and '11.541666666666666' in text and 'integrated_multimodal_description' in text
    assert '<Picture 1>' not in text and SKILL_COMPANIONS[name] == ('h3-official-prompt-optimization',) and name in BOARD_SKILLS
    assert name in (builtin_skills() / 'h3-prompt-optimization' / 'SKILL.md').read_text(encoding='utf-8')
    assert name in (builtin_skills() / 'h3-long-video-storyboard' / 'SKILL.md').read_text(encoding='utf-8')
