"""Long-video boards: one row per hop, a lead job per run and one job per regenerated row; HTTP is mocked."""
import asyncio
from io import BytesIO
import json
import re
from urllib.parse import parse_qs
from types import SimpleNamespace
from typing import get_args
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from opendirector.application.creation_canvas import asset_ref, current_asset
from opendirector.application.creation_generation import CreationGeneration
from opendirector.application.creation_history import CreationHistory
from opendirector.application.creation_node_versions import blocking_version_jobs
from opendirector.application.creation_pipeline import PipelineExecutor
from opendirector.application.long_video_board import version_seams
from opendirector.application.creation_tool_assets import CreationToolAssets
from opendirector.domain.creation.commands import LongVideoBoardCreate, parse_command
from opendirector.domain.creation.index import object_index
from opendirector.domain.creation.pipeline import GroupPipelineScope, SelectionPipelineScope, compile_pipeline
from opendirector.domain.h3_long_video import board_row_limit, board_seconds, row_seconds
from opendirector.domain.rule_facts import facts_payload
from opendirector.domain.projects import ProjectError
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.providers import GenerationProviders
from opendirector_api.localization import localized_error_for_language
from generation_helpers import new_project, settled
from test_creation_canvas_service import media, send, ver
from test_h3_long_video import clip, form_parts, saved, saved_t2va  # noqa: F401  (clip is a fixture)


pytestmark = pytest.mark.cpu


@pytest.fixture
def anyio_backend():
    return 'asyncio'


class Service:
    """The long-video service: each poll finishes one hop; a re-roll or regen key names the revision it made.

    A regen can be refused with ``refuse`` (status, error) or fail as it runs with ``fail`` (error).
    """

    def __init__(self, clip, *, reject_create=False, refuse=None, fail=None):
        self.jobs, self.calls, self.clip, self.reject_create = {}, [], clip, reject_create
        self.refuse, self.fail = refuse, fail

    def handle(self, request):
        self.calls.append(request)
        path, method = request.url.path, request.method
        if method == 'POST' and path == '/api/jobs':
            if self.reject_create:
                return httpx.Response(400, json={'error': {'message': 'bad request'}})
            if request.headers['content-type'] == 'application/x-www-form-urlencoded':
                parts = [(name, None, value.encode()) for name, (value,) in parse_qs(request.content.decode()).items()]
            else:
                parts = form_parts(request)
            fields = {name: data.decode() for name, filename, data in parts if filename is None}
            board = json.loads(fields['storyboard'])
            images = [data for name, filename, data in parts if name == 'images']
            self.jobs.setdefault(fields['id'], dict(
                id=fields['id'], status='queued', revision=1, rerolls=[], revisions={}, fields=fields, board=board, images=images,
                hops=[dict(i=k, status='queued', r=None, tries=[], done={}) for k in range(len(board['segments']))]))
            return httpx.Response(202, json={'id': fields['id'], 'job': {}, 'queue_position': 0})
        match = re.fullmatch(r'/api/jobs/([^/]+)(/.*)?', path)
        job, rest = self.jobs.get(match[1]), match[2] or ''
        if job is None:
            return httpx.Response(404, json={'error': {'message': 'no such job'}})
        if method == 'GET' and not rest:
            self.step(job)
            return httpx.Response(200, json={key: value for key, value in job.items() if key not in {'fields', 'board', 'images'}})
        if method == 'POST' and rest == '/images':
            new = [data for name, filename, data in form_parts(request) if name == 'images']
            indexes = []
            for data in new:
                if data not in job['images']:
                    job['images'].append(data)
                indexes.append(job['images'].index(data))
            return httpx.Response(200, json={'id': job['id'], 'indices': indexes})
        if method == 'POST' and rest == '/reroll':
            body = json.loads(request.content)
            prior = next((item for item in job['rerolls'] if item['key'] == body['key']), None)
            if prior is None:
                job['revision'] += 1
                job['status'] = 'queued'
                for slot in job['hops'][body['hop']:]:
                    slot['status'] = 'queued'
                prior = dict(key=body['key'], revision=job['revision'], hop=body['hop'], until=len(job['hops']) - 1, body=body)
                job['rerolls'].append(prior)
            return httpx.Response(200, json={'id': job['id'], 'revision': prior['revision'], 'from_hop': prior['hop'],
                                             'to_hop': prior['until']})
        if method == 'POST' and rest == '/regen':
            body = json.loads(request.content)
            assert set(body) - {'images'} == {'hop', 'key', 'prompt', 'seed'} and body['seed'] in {'new', 'keep'}
            if self.refuse:
                return httpx.Response(self.refuse[0], json={'error': self.refuse[1]})
            prior = next((item for item in job['rerolls'] if item['key'] == body['key']), None)
            if prior is None:
                job['revision'] += 1
                job['status'] = 'queued'
                job['hops'][body['hop']]['status'] = 'queued'
                prior = dict(key=body['key'], revision=job['revision'], hop=body['hop'], until=body['hop'], mode='regen', body=body)
                job['rerolls'].append(prior)
            return httpx.Response(202, json={'id': job['id'], 'revision': prior['revision'], 'from_hop': prior['hop'],
                                             'to_hop': prior['until'], 'mode': 'regen', 'tail': True, 'head': True})
        if method == 'GET' and rest.startswith('/hops/'):
            return httpx.Response(200, content=self.clip)
        if method == 'GET' and rest.startswith('/file/final_v'):
            return httpx.Response(200, content=self.clip)
        pytest.fail(f'unexpected request {method} {path}')

    def downloads(self):
        return [str(request.url).split('/api/jobs/', 1)[1] for request in self.calls
                if request.method == 'GET' and ('/hops/' in request.url.path or '/file/' in request.url.path)]

    def step(self, job):
        if job['status'] not in {'queued', 'running'}:
            return
        job['status'] = 'running'
        revision = str(job['revision'])
        edit = next((item for item in job['rerolls'] if str(item['revision']) == revision and item.get('mode') == 'regen'), None)
        slot = next((slot for slot in job['hops'] if slot['status'] == 'queued'), None)
        if slot is None:
            for value in job['hops']:
                value['done'].setdefault(revision, value['r'])
            locked = edit is not None and edit['hop'] + 1 < len(job['hops'])
            job['revisions'][revision] = dict(
                mode='regen' if edit else 'chain', tries=[value['r'] for value in job['hops']],
                seams=[dict(hop=k, video_identical=True, audio_xcorr=0.99512, audio_lag_samples=0, overlap_ok=True,
                            entry=dict(F=255, W=4.2, entry=3.1, step_db=1.5, lf_db=2.0, flag='review', null={}, version=1)
                            if locked and k == edit['hop'] + 1 else None,
                            status='review' if locked and k == edit['hop'] + 1 else 'match') for k in range(1, len(job['hops']))],
                tail_lock=dict(hop=edit['hop'], frames=[260, 277], identical=True) if locked else None)
            job.update(status='completed', final=f'final_v{revision}.mp4')
            return
        if edit is not None and self.fail:
            edit['error'] = self.fail
            slot['status'] = 'completed'
            job['status'] = 'failed'
            return
        attempt = len(slot['tries'])
        slot['tries'].append(dict(r=attempt, rev=job['revision']))
        slot['r'] = attempt
        if edit is None:
            slot['done'][revision] = attempt
        slot['status'] = 'completed'


def picture(color):
    output = BytesIO()
    Image.new('RGB', (64, 36), color).save(output, 'PNG')
    return output.getvalue()


ROWS = [dict(imagePrompt='夜市面摊全景', videoPrompt='[Shot 1] <Picture 1> 里的面摊开张，摊主揭开锅盖。'),
        dict(imagePrompt='摊主特写', videoPrompt='[Shot 1] 镜头推近 <Picture 1> 中的摊主捞面。')]
ROWS3 = [*ROWS, dict(imagePrompt='收摊', videoPrompt='[Shot 1] <Picture 1> 里的摊主收起灯笼。')]


def create(project, configs, rows, **extra):
    projects, pid, session = project
    video = saved(configs)
    image = configs.save('image', 'https://ark.test', 'image', 'key')
    receipt = send(projects, pid, 'longVideo.createBoard', session=session, title='夜市', videoModelConfigId=video['id'],
                   imageModelConfigId=image['id'], aspectRatio='9:16', rows=rows, **extra)
    assert receipt.status == 'applied', receipt
    return video


def place(project, row_id, value, title):
    """Put an imported picture or clip on the canvas as a material node."""
    projects, pid, session = project
    asset = next(asset for asset in projects.snapshot(pid).assets if str(asset.id) == value['id'])
    item_id = uuid4()
    assert send(projects, pid, 'canvas.show', session=session, item=dict(
        id=item_id, projectId=pid, kind=asset.kind, title=title, parentId=row_id,
        binding=dict(role='material', objectRef=asset_ref(asset).model_dump(mode='json')))).status == 'applied'
    return item_id


def connect(project, hop, item_id):
    projects, pid, session = project
    snapshot = projects.snapshot(pid)
    spec = next(spec for spec in snapshot.generationSpecs if spec.id == hop.binding.objectRef.id)
    hop = next(item for item in snapshot.canvasItems if item.id == hop.id)
    reference = dict(id=uuid4(), projectId=pid, targetSpecId=spec.id, binding='follow_current',
                     source=dict(objectType='canvas_item', id=item_id))
    assert send(projects, pid, 'reference.add', session=session, versions=[ver('generation_spec', spec), ver('canvas_item', hop)],
                reference=reference).status == 'applied'
    return reference['id']


@pytest.fixture
def layout(tmp_path):
    project = new_project(tmp_path)
    configs = ModelConfigs(project[0].local.repository)
    return project, create(project, configs, ROWS, characterPrompt='柴犬厨师和女生的角色设定图')


def built(tmp_path, rows):
    """A board whose rows have no storyboard prompts; each row's own picture is connected to its hop node."""
    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(projects.local.repository)
    video = create(project, configs, [dict(videoPrompt=row['videoPrompt']) for row in rows])
    tools = CreationToolAssets(projects)
    pictures = [tools.import_file(str(pid), str(uuid4()), f'shot{n}.png', picture(color), session)
                for n, color in enumerate(('red', 'blue', 'green', 'white'))]
    _, _, hops = nodes(projects, pid)
    for hop, value in zip(hops, pictures):
        connect(project, hop, place(project, hop.parentId, value, '分镜图'))
    return project, CreationGeneration(projects, configs), video, pictures


@pytest.fixture
def board(tmp_path):
    return built(tmp_path, ROWS)


@pytest.fixture
def long_board(tmp_path):
    return built(tmp_path, ROWS3)


def nodes(projects, pid):
    snapshot = projects.snapshot(pid)
    groups = {item.id: item for item in snapshot.canvasItems if item.kind == 'group'}
    videos = [item for item in snapshot.canvasItems if item.kind == 'video' and item.parentId in groups]
    final = next(item for item in videos if groups[item.parentId].longVideo.role == 'board')
    hops = sorted((item for item in videos if groups[item.parentId].longVideo.role == 'row'),
                  key=lambda item: groups[item.parentId].longVideo.hop)
    return snapshot, final, hops


def submit(projects, pid, item, **options):
    snapshot = projects.snapshot(pid)
    item = next(value for value in snapshot.canvasItems if value.id == item.id)
    spec = next(spec for spec in snapshot.generationSpecs if spec.id == item.binding.objectRef.id)
    return parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
                              expectedVersions=[ver('generation_spec', spec), ver('canvas_item', item)],
                              payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id, **options)))


def serve(runner, service):
    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(service.handle), 0, ())


async def ran(runner, projects, pid, session, item, **options):
    receipt = await runner.execute(submit(projects, pid, item, **options), session=session)
    assert receipt.status == 'accepted', receipt
    await settled(runner)
    return receipt


def test_the_browser_reads_a_board_s_hop_frames_and_row_limit_from_the_shared_facts():
    facts = facts_payload()
    for kind, has_video in (('image', False), ('video', True)):
        first, step = facts['h3LongVideoHopFrames'][kind]
        assert (row_seconds(0, has_video), row_seconds(1, has_video)) == (first / facts['h3LongVideoFps'], step / facts['h3LongVideoFps'])
        assert board_seconds(3, has_video) == (first + 2 * step) / facts['h3LongVideoFps']
        assert facts['h3LongVideoRowLimit'][kind] == board_row_limit(has_video)
    assert (board_row_limit(False), board_row_limit(True)) == (28, 70)
    assert facts['h3LongVideoRatios'] == list(get_args(LongVideoBoardCreate.model_fields['aspectRatio'].annotation))


def test_a_board_lays_out_one_row_per_hop(layout):
    (projects, pid, _), video = layout
    snapshot, final, hops = nodes(projects, pid)
    group = next(item for item in snapshot.canvasItems if item.id == final.parentId)
    assert group.title == '夜市' and group.longVideo.role == 'board'
    specs = {spec.id: spec for spec in snapshot.generationSpecs}
    assert specs[final.binding.objectRef.id].parameters.durationSeconds == pytest.approx(board_seconds(2, False))
    assert [specs[hop.binding.objectRef.id].parameters.durationSeconds for hop in hops] == [row_seconds(0, False), row_seconds(1, False)]

    def sources(item):
        refs = [ref for ref in snapshot.references if ref.targetSpecId == item.binding.objectRef.id]
        return [ref.source.id for ref in sorted(refs, key=lambda ref: ref.order)]

    header = [item for item in snapshot.canvasItems if item.parentId == group.id]
    sheet = next(item for item in header if item.kind == 'image')
    card = next(item for item in header if item.kind == 'text')
    assert sheet.title == '角色设定图' and sources(sheet) == [card.id]
    previous = None
    for hop in hops:
        row = [item for item in snapshot.canvasItems if item.parentId == hop.parentId]
        text = next(item for item in row if item.kind == 'text')
        image = next(item for item in row if item.kind == 'image')
        # A keyframe edits from the sheet and the keyframe before it; the hop sees the sheet, then its keyframe.
        assert sources(image) == [text.id, sheet.id, *([previous.id] if previous else [])]
        assert sources(hop) == [sheet.id, image.id]
        spec = specs[hop.binding.objectRef.id]
        assert str(spec.modelConfigId) == video['id'] and spec.promptContent is None and '<Picture 1>' in spec.prompt
        previous = image


@pytest.mark.anyio
async def test_the_final_node_runs_every_row_and_each_hop_lands_on_its_row(board, clip):
    (projects, pid, session), runner, _, pictures = board
    service = Service(clip)
    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(service.handle), 0, ())
    try:
        _, final, hops = nodes(projects, pid)
        receipt = await runner.execute(submit(projects, pid, final), session=session)
        assert receipt.status == 'accepted' and len(receipt.jobIds) == 3
        await settled(runner)
        snapshot, final, hops = nodes(projects, pid)
        jobs = {job.id: job for job in snapshot.jobs}
        lead = next(job for job in jobs.values() if 'board' in job.adapterParameters)
        assert lead.status == "succeeded", (lead.errorDetails, [(j.status, j.errorDetails) for j in jobs.values()])
        assert lead.externalTaskId == f"od_{lead.id.hex}"
        created = service.jobs[lead.externalTaskId]
        assert created['fields']['break_cuts'] == 'off' and created['fields']['duration'] == '0'
        segments = created['board']['segments']
        assert [segment['images'] for segment in segments] == [[0], [1]]
        assert segments[0]['prompt'].startswith('[Shot 1] <Picture 1> 里的面摊开张')
        assert segments[1]['duration'] == pytest.approx(row_seconds(1, False))
        assert created['images'] == [picture('red'), picture('blue')]
        assets = {asset.id: asset for asset in snapshot.assets}
        for hop, item in enumerate(hops):
            job = next(job for job in jobs.values() if job.originItemId == item.id)
            assert job.status == 'succeeded' and job.externalTaskId == f'{lead.externalTaskId}.r1.h{hop}'
            assert job.asset is not None and assets[job.asset.assetId].kind == 'video'
        assert sum(request.method == 'POST' for request in service.calls) == 1
        base = lead.externalTaskId
        assert sorted(service.downloads()) == sorted([f'{base}/hops/0/preview?r=0', f'{base}/hops/1/preview?r=0',
                                                      f'{base}/file/final_v1.mp4'])
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_regenerating_a_row_rerolls_that_hop_and_the_later_ones(board, clip):
    project, runner, _, pictures = board
    projects, pid, session = project
    service = Service(clip)
    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(service.handle), 0, ())
    try:
        _, final, hops = nodes(projects, pid)
        await runner.execute(submit(projects, pid, final), session=session)
        await settled(runner)
        snapshot, final, hops = nodes(projects, pid)
        spec = next(spec for spec in snapshot.generationSpecs if spec.id == hops[1].binding.objectRef.id)
        old = next(ref for ref in snapshot.references if ref.targetSpecId == spec.id)
        assert send(projects, pid, 'reference.remove', session=session,
                    versions=[ver('generation_spec', spec), ver('reference', old)], referenceId=old.id).status == 'applied'
        connect(project, hops[1], place(project, hops[1].parentId, pictures[2], '新分镜图'))
        snapshot = projects.snapshot(pid)
        spec = next(spec for spec in snapshot.generationSpecs if spec.id == spec.id and spec.id == hops[1].binding.objectRef.id)
        assert send(projects, pid, 'generationSpec.setPrompt', session=session, versions=[ver('generation_spec', spec)],
                    specId=spec.id, prompt='[Shot 1] 镜头推近 <Picture 1> 中的摊主转身鞠躬。').status == 'applied'
        receipt = await runner.execute(submit(projects, pid, hops[1]), session=session)
        assert receipt.status == 'accepted' and len(receipt.jobIds) == 2
        await settled(runner)
        snapshot, final, hops = nodes(projects, pid)
        leads = sorted((job for job in snapshot.jobs if 'board' in job.adapterParameters), key=lambda job: job.createdAt)
        first, second = leads
        assert second.status == 'succeeded' and second.previousJobId == first.id
        service_job = service.jobs[first.externalTaskId]
        assert second.externalTaskId == f'{first.externalTaskId}.r2'
        reroll = service_job['rerolls'][0]['body']
        assert reroll['hop'] == 1 and reroll['key'] == second.id.hex
        assert reroll['prompts'] == {'1': '[Shot 1] 镜头推近 <Picture 1> 中的摊主转身鞠躬。'}
        assert reroll['images'] == {'1': [2]} and service_job['images'][2] == picture('green')
        row_jobs = [job for job in snapshot.jobs if job.originItemId == hops[1].id]
        assert [job.externalTaskId for job in sorted(row_jobs, key=lambda job: job.createdAt)] == [
            f'{first.externalTaskId}.r1.h1', f'{first.externalTaskId}.r2.h1']
        assert all(job.status == 'succeeded' for job in row_jobs)
        assert len([job for job in snapshot.jobs if job.originItemId == hops[0].id]) == 1
        base = first.externalTaskId
        assert service.downloads()[-2:] in ([f'{base}/hops/1/preview?r=1', f'{base}/file/final_v2.mp4'],
                                            [f'{base}/file/final_v2.mp4', f'{base}/hops/1/preview?r=1'])
    finally:
        await runner.close()


def test_a_row_regenerates_only_after_the_whole_video_ran(board):
    (projects, pid, session), runner, _, _ = board
    _, _, hops = nodes(projects, pid)
    receipt = runner.prepare(submit(projects, pid, hops[1]), session=session)
    assert receipt.status == 'rejected' and receipt.issues[0].code == 'h3_long_video_board'
    assert '先生成整条长视频' in receipt.issues[0].message


def test_a_row_without_a_connected_image_is_rejected(board):
    (projects, pid, session), runner, _, _ = board
    snapshot, final, hops = nodes(projects, pid)
    spec = next(spec for spec in snapshot.generationSpecs if spec.id == hops[0].binding.objectRef.id)
    ref = next(ref for ref in snapshot.references if ref.targetSpecId == spec.id)
    assert send(projects, pid, 'reference.remove', session=session, versions=[ver('generation_spec', spec), ver('reference', ref)],
                referenceId=ref.id).status == 'applied'
    receipt = runner.prepare(submit(projects, pid, final), session=session)
    assert receipt.status == 'rejected' and '第 1 行需要至少一张分镜图' in receipt.issues[0].message
    assert not projects.snapshot(pid).jobs


@pytest.mark.anyio
async def test_rows_stop_waiting_when_the_run_was_never_submitted(board, clip):
    (projects, pid, session), runner, _, _ = board
    service = Service(clip, reject_create=True)
    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(service.handle), 0, ())
    try:
        _, final, _ = nodes(projects, pid)
        await runner.execute(submit(projects, pid, final), session=session)
        await settled(runner)
        jobs = projects.snapshot(pid).jobs
        assert {job.status for job in jobs} == {'failed'}
        assert all('没有提交成功' in job.errorDetails.message for job in jobs if 'hop' in job.adapterParameters)
    finally:
        await runner.close()


def test_a_board_rejects_a_second_run_while_one_is_active(board):
    (projects, pid, session), runner, _, _ = board
    _, final, hops = nodes(projects, pid)
    assert runner.prepare(submit(projects, pid, final), session=session).status == 'accepted'
    receipt = runner.prepare(submit(projects, pid, hops[0]), session=session)
    assert receipt.status == 'rejected' and '正在生成' in receipt.issues[0].message


def test_precheck_checks_each_node_as_the_board_run_it_starts(board):
    (projects, pid, _), runner, _, _ = board
    snapshot, final, hops = nodes(projects, pid)
    lead, first, second = runner.precheck(snapshot, (final.binding.objectRef.id, *(hop.binding.objectRef.id for hop in hops)))['items']
    assert lead['ready'], lead['issues']
    assert lead['estimatedDurationSeconds'] == pytest.approx(board_seconds(2, False))
    assert first['ready'] and first['estimatedDurationSeconds'] == pytest.approx(row_seconds(0, False))
    assert not second['ready'] and second['issues'][0]['code'] == 'h3_long_video_board'
    assert '先生成整条长视频' in second['issues'][0]['message']


def test_precheck_limits_a_board_s_rows(board, monkeypatch):
    (projects, pid, _), runner, _, _ = board
    monkeypatch.setattr('opendirector.application.creation_generation.board_row_limit', lambda has_video: 1)
    snapshot, final, _ = nodes(projects, pid)
    item, = runner.precheck(snapshot, (final.binding.objectRef.id,))['items']
    assert not item['ready'] and item['issues'][0]['code'] == 'h3_long_video_board'
    assert '最多 1 行' in item['issues'][0]['message']


def test_creating_a_board_replays_and_can_be_undone(tmp_path):
    project = new_project(tmp_path)
    projects, pid, session = project
    video = saved(ModelConfigs(projects.local.repository))
    image = ModelConfigs(projects.local.repository).save('image', 'https://ark.test', 'image', 'key')
    request = parse_command(dict(commandId=uuid4(), projectId=pid, type='longVideo.createBoard', payload=dict(
        title='夜市', videoModelConfigId=video['id'], imageModelConfigId=image['id'], rows=ROWS)))
    receipt = projects.execute(request, session=session)
    assert receipt.status == 'applied'
    after = projects.snapshot(pid)
    assert projects.execute(request, session=session) == receipt
    assert projects.snapshot(pid).canvasItems == after.canvasItems
    undo = send(projects, pid, 'history.undo', session=session,
                versions=[*(ver('canvas_item', item) for item in after.canvasItems),
                          *(ver('generation_spec', spec) for spec in after.generationSpecs),
                          *(ver('reference', ref) for ref in after.references)], targetCommandId=request.commandId)
    assert undo.status == "applied", [issue.message for issue in undo.issues]
    assert not any(item.visible for item in projects.snapshot(pid).canvasItems)


def test_prompt_optimization_sees_where_a_hop_sits_on_its_board(layout):
    from opendirector.application.long_video_board import row_context
    (projects, pid, _), _ = layout
    snapshot, final, hops = nodes(projects, pid)
    assert row_context(snapshot, final) is None
    first, second = (row_context(snapshot, hop) for hop in hops)
    assert first == dict(hop=1, rows=2, continues=False, previousPrompt=None)
    assert second == dict(hop=2, rows=2, continues=True, previousPrompt=ROWS[0]['videoPrompt'])


@pytest.mark.anyio
async def test_this_hop_only_accepts_the_lead_and_that_row_s_job(long_board, clip):
    (projects, pid, session), runner, _, _ = long_board
    serve(runner, Service(clip))
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        receipt = runner.prepare(submit(projects, pid, hops[1], longVideoScope='hop', longVideoSeed='keep'), session=session)
        assert receipt.status == 'accepted', receipt
        jobs = {job.id: job for job in projects.snapshot(pid).jobs}
        accepted = [jobs[job_id] for job_id in receipt.jobIds]
        lead, = (job for job in accepted if 'board' in job.adapterParameters)
        row, = (job for job in accepted if 'hop' in job.adapterParameters)
        assert len(accepted) == 2 and row.originItemId == hops[1].id
        board = lead.adapterParameters['board']
        assert (board['scope'], board['seedMode'], board['fromHop'], board['create']) == ('hop', 'keep', 1, False)
        assert [item['hop'] for item in board['rows']] == [1] and row.adapterParameters['hop']['scope'] == 'hop'
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_onward_stays_the_default_scope(long_board, clip):
    (projects, pid, session), runner, _, _ = long_board
    serve(runner, Service(clip))
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        receipt = runner.prepare(submit(projects, pid, hops[1]), session=session)
        jobs = {job.id: job for job in projects.snapshot(pid).jobs}
        lead, = (jobs[job_id] for job_id in receipt.jobIds if 'board' in jobs[job_id].adapterParameters)
        assert len(receipt.jobIds) == 3 and lead.adapterParameters['board']['scope'] == 'onward'
        assert {jobs[job_id].adapterParameters['hop']['index'] for job_id in receipt.jobIds if job_id != lead.id} == {1, 2}
    finally:
        await runner.close()


def test_a_scope_belongs_to_a_board_row(board):
    (projects, pid, session), runner, _, _ = board
    _, final, hops = nodes(projects, pid)
    receipt = runner.prepare(submit(projects, pid, final, longVideoScope='hop'), session=session)
    assert receipt.status == 'rejected' and receipt.issues[0].code == 'h3_long_video_scope'
    assert '成片节点会整条重新生成' in receipt.issues[0].message
    plain, _ = media((projects, pid, session), 'video', purpose='generation')
    receipt = runner.prepare(submit(projects, pid, plain, longVideoScope='onward'), session=session)
    assert receipt.status == 'rejected' and receipt.issues[0].code == 'h3_long_video_scope'
    receipt = runner.prepare(submit(projects, pid, hops[1], longVideoScope='hop'), session=session)
    assert receipt.status == 'rejected' and '先生成整条长视频' in receipt.issues[0].message
    with pytest.raises(ValueError):
        submit(projects, pid, hops[1], longVideoSeed='keep')
    with pytest.raises(ValueError):
        submit(projects, pid, hops[1], longVideoScope='onward', longVideoSeed='new')
    assert not projects.snapshot(pid).jobs


@pytest.mark.anyio
async def test_a_board_with_a_reference_video_regenerates_only_onward(tmp_path, clip):
    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(projects.local.repository)
    dance = CreationToolAssets(projects).import_file(str(pid), str(uuid4()), 'dance.mp4', clip, session)
    create(project, configs, [dict(videoPrompt=row['videoPrompt']) for row in ROWS],
           referenceItemIds=[str(place(project, None, dance, '参考视频'))])
    runner = CreationGeneration(projects, configs)
    serve(runner, Service(clip))
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        before = projects.snapshot(pid).jobs
        receipt = runner.prepare(submit(projects, pid, hops[1], longVideoScope='hop'), session=session)
        assert receipt.status == 'rejected' and receipt.issues[0].code == 'h3_long_video_scope'
        assert receipt.issues[0].objectId == hops[1].id and '带参考视频' in receipt.issues[0].message
        assert projects.snapshot(pid).jobs == before
        assert runner.prepare(submit(projects, pid, hops[1], longVideoScope='onward'), session=session).status == 'accepted'
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_a_pipeline_cannot_run_a_board_s_video_nodes(layout):
    (projects, pid, session), _ = layout
    configs = ModelConfigs(projects.local.repository)
    runner = CreationGeneration(projects, configs)
    runner.provider = GenerationProviders(runner.store, httpx.MockTransport(lambda request: httpx.Response(500, json={})), 0, ())
    pipelines = runner.pipelines = PipelineExecutor(projects, runner, configs)
    try:
        snapshot, final, hops = nodes(projects, pid)
        row = hops[1].parentId
        plan = await pipelines.plan(pid, GroupPipelineScope(kind='group', groupId=row))
        assert [(issue['code'], issue['itemId']) for issue in plan['issues']] == [('h3_long_video_pipeline', str(hops[1].id))]
        for scope in (dict(kind='group', groupId=str(row)), dict(kind='group', groupId=str(final.parentId)),
                      dict(kind='selection', itemIds=[str(final.id)])):
            with pytest.raises(ProjectError) as error:
                await runner.execute(parse_command(dict(type='pipeline.start', projectId=pid, commandId=uuid4(),
                                                        payload=dict(scope=scope))), session=session)
            assert error.value.code == 'h3_long_video_pipeline' and error.value.status == 409
        assert not projects.snapshot(pid).jobs
        images = [str(item.id) for item in snapshot.canvasItems if item.kind == 'image' and item.binding.role == 'generation']
        plan = await pipelines.plan(pid, SelectionPipelineScope(kind='selection', itemIds=images))
        assert len(images) == 3 and not plan['issues'] and {step['itemId'] for step in plan['steps']} == set(images)
        receipt = await runner.execute(parse_command(dict(type='pipeline.start', projectId=pid, commandId=uuid4(),
                                                          payload=dict(scope=dict(kind='selection', itemIds=images)))), session=session)
        assert receipt.status == 'applied' and receipt.pipelineExecutionId
        for _ in range(500):
            status = await pipelines.status(pid, receipt.pipelineExecutionId)
            if status['status'] in {'succeeded', 'failed'}:
                break
            await asyncio.sleep(0.02)
        assert status['steps'][0]['status'] in {'succeeded', 'failed'}
        assert all(step['issue'] is None or step['issue']['code'] != 'h3_long_video_pipeline' for step in status['steps'])
        assert not any({'board', 'hop'} & set(job.adapterParameters) for job in projects.snapshot(pid).jobs)
    finally:
        await pipelines.close()
        await runner.close()


@pytest.mark.anyio
async def test_a_pipeline_compiled_before_the_board_check_cannot_run_a_board_s_video_node(board, clip, monkeypatch):
    (projects, pid, session), runner, _, _ = board
    service = Service(clip)
    serve(runner, service)
    pipelines = runner.pipelines = PipelineExecutor(projects, runner, ModelConfigs(projects.local.repository))
    monkeypatch.setattr(PipelineExecutor, '_compile', lambda self, project_id, scope, **options: compile_pipeline(
        self.projects.snapshot(project_id), scope, **options))
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        jobs, calls = len(projects.snapshot(pid).jobs), len(service.calls)
        start = parse_command(dict(type='pipeline.start', projectId=pid, commandId=uuid4(), payload=dict(
            scope=dict(kind='selection', itemIds=[str(hops[1].id)]), cachePolicy='force_all')))
        retry = parse_command(dict(type='pipeline.retry', projectId=pid, commandId=uuid4(),
                                   payload=dict(executionId=start.commandId)))
        for command in (start, retry):
            assert (await runner.execute(command, session=session)).status == 'applied'
            for _ in range(500):
                status = await pipelines.status(pid, start.commandId)
                if status['status'] in {'succeeded', 'failed'}:
                    break
                await asyncio.sleep(0.02)
            assert status['status'] == 'failed' and status['steps'][0]['issue']['code'] == 'h3_long_video_pipeline'
        assert len(projects.snapshot(pid).jobs) == jobs and len(service.calls) == calls
    finally:
        await pipelines.close()
        await runner.close()


def set_prompt(project, item, prompt):
    projects, pid, session = project
    snapshot = projects.snapshot(pid)
    spec = next(spec for spec in snapshot.generationSpecs if spec.id == item.binding.objectRef.id)
    assert send(projects, pid, 'generationSpec.setPrompt', session=session, versions=[ver('generation_spec', spec)],
                specId=spec.id, prompt=prompt).status == 'applied'


def leads(snapshot):
    return sorted((job for job in snapshot.jobs if 'board' in job.adapterParameters), key=lambda job: job.createdAt)


def row_jobs(snapshot, item):
    return sorted((job for job in snapshot.jobs if job.originItemId == item.id), key=lambda job: job.createdAt)


def facts(job):
    return job.technicalCheck.facts['h3LongVideo']


def everything(snapshot):
    return [ver(kind, obj) for (kind, _), obj in object_index(snapshot).items()]


def apply_version(project, item, asset):
    projects, pid, session = project
    return send(projects, pid, 'canvas.applyVersion', session=session, versions=everything(projects.snapshot(pid)),
                itemId=item.id, asset=asset_ref(asset))


def select(project, item, result):
    projects, pid, session = project
    snapshot = projects.snapshot(pid)
    spec = next(spec for spec in snapshot.generationSpecs if spec.id == item.binding.objectRef.id)
    return send(projects, pid, 'result.select', session=session, versions=[ver('generation_spec', spec)],
                specId=spec.id, resultId=result.id)


@pytest.mark.anyio
async def test_this_hop_only_regenerates_one_hop_between_its_neighbours(long_board, clip):
    project, runner, _, pictures = long_board
    projects, pid, session = project
    service = Service(clip)
    serve(runner, service)
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        snapshot = projects.snapshot(pid)
        spec = next(spec for spec in snapshot.generationSpecs if spec.id == hops[1].binding.objectRef.id)
        old = next(ref for ref in snapshot.references if ref.targetSpecId == spec.id)
        assert send(projects, pid, 'reference.remove', session=session,
                    versions=[ver('generation_spec', spec), ver('reference', old)], referenceId=old.id).status == 'applied'
        connect(project, hops[1], place(project, hops[1].parentId, pictures[3], '新分镜图'))
        set_prompt(project, hops[1], '[Shot 1] 镜头推近 <Picture 1> 中的摊主转身鞠躬。')
        before = len(service.calls)
        receipt = await ran(runner, projects, pid, session, hops[1], longVideoScope='hop', longVideoSeed='keep')
        assert len(receipt.jobIds) == 2
        snapshot, final, hops = nodes(projects, pid)
        first, second = leads(snapshot)
        base = first.externalTaskId
        assert second.status == 'succeeded' and second.externalTaskId == f'{base}.r2'
        posts = [request for request in service.calls[before:] if request.method == 'POST']
        assert [request.url.path.rsplit('/', 1)[1] for request in posts] == ['images', 'regen']
        assert [data for name, _, data in form_parts(posts[0]) if name == 'images'] == [picture('white')]
        assert json.loads(posts[1].content) == {'hop': 1, 'key': second.id.hex, 'prompt': '[Shot 1] 镜头推近 <Picture 1> 中的摊主转身鞠躬。',
                                                'images': [3], 'seed': 'keep'}
        assert [len(row_jobs(snapshot, item)) for item in hops] == [1, 2, 1]
        results = {spec.id: [result for result in snapshot.results if result.specId == spec.id] for spec in snapshot.generationSpecs}
        assert [len(results[item.binding.objectRef.id]) for item in (final, *hops)] == [2, 1, 2, 1]
        specs = {spec.id: spec for spec in snapshot.generationSpecs}
        assert specs[final.binding.objectRef.id].currentResultId == next(result.id for result in results[final.binding.objectRef.id]
                                                                         if result.jobId == second.id)
        row = row_jobs(snapshot, hops[1])[-1]
        assert row.status == 'succeeded' and row.externalTaskId == f'{base}.r2.h1'
        assert specs[hops[1].binding.objectRef.id].currentResultId == next(result.id for result in results[hops[1].binding.objectRef.id]
                                                                            if result.jobId == row.id)
        assert service.downloads()[-2:] in ([f'{base}/hops/1/preview?r=1', f'{base}/file/final_v2.mp4'],
                                            [f'{base}/file/final_v2.mp4', f'{base}/hops/1/preview?r=1'])
        lead = facts(second)
        assert (lead['revision'], lead['scope'], lead['hop'], lead['tries']) == (2, 'hop', 1, [0, 1, 0])
        assert [(seam['hop'], seam['status']) for seam in lead['seams']] == [(1, 'match'), (2, 'review')]
        assert lead['seams'][1]['entry'] == dict(flag='review', W=4.2, entry=3.1, stepDb=1.5, lfDb=2.0)
        assert lead['seams'][0] == dict(hop=1, status='match', overlapOk=True, videoIdentical=True, audioXcorr=0.9951,
                                        audioLagSamples=0, entry=None)
        assert lead['tailLock'] == dict(hop=1, identical=True)
        hop = facts(row)
        assert (hop['revision'], hop['scope'], hop['hop'], hop['try']) == (2, 'hop', 1, 1)
        assert (hop['head']['hop'], hop['head']['status'], hop['tail']['hop'], hop['tail']['status']) == (1, 'match', 2, 'review')
        assert hop['tailLock'] == dict(hop=1, identical=True)
        created = facts(row_jobs(snapshot, hops[0])[0])
        assert (created['revision'], created['scope'], created['hop'], created['try']) == (1, 'create', 0, 0)
        assert (facts(first)['scope'], facts(first)['tries']) == ('create', [0, 0, 0])
    finally:
        await runner.close()


@pytest.mark.anyio
async def test_versions_say_which_run_made_them_and_what_the_final_video_uses(long_board, clip):
    project, runner, _, _ = long_board
    projects, pid, session = project
    serve(runner, Service(clip))
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        await ran(runner, projects, pid, session, hops[1], longVideoScope='hop')
        history = CreationHistory(projects)

        def listed(item):
            return [(row['longVideo']['revision'], row['longVideo']['scope'], row['longVideo']['hop'], row['longVideo']['inFinal'])
                    for row in history.node_versions(pid, item.id)['versions']]

        assert listed(final) == [(2, 'hop', None, True), (1, 'create', None, False)]
        assert listed(hops[1]) == [(2, 'hop', 1, True), (1, 'create', 1, False)]
        assert listed(hops[0]) == [(1, 'create', 0, True)]
        assert history.node_versions(pid, hops[1].id)['versions'][0]['longVideo']['seams']['try'] == 1
    finally:
        await runner.close()


def test_a_row_finished_before_its_splice_takes_its_seams_from_that_run_s_lead():
    seams = [dict(hop=1, status='match'), dict(hop=2, status='review')]
    lead = SimpleNamespace(id=uuid4(), adapterParameters={'board': {}}, technicalCheck=SimpleNamespace(
        facts={'h3LongVideo': dict(revision=3, scope='onward', hop=1, tries=[0, 1, 1], seams=seams, tailLock=dict(hop=1, identical=True))}))

    def row(index, revision=3, **facts):
        return SimpleNamespace(id=uuid4(), adapterParameters={'hop': dict(index=index, lead=str(lead.id))}, technicalCheck=SimpleNamespace(
            facts={'h3LongVideo': dict(revision=revision, scope='onward', hop=index, **facts)}))

    snapshot = SimpleNamespace(jobs=[lead])
    assert version_seams(snapshot, row(1, **{'try': 1})) == dict(revision=3, scope='onward', hop=1, **{'try': 1},
                                                                 head=seams[0], tail=seams[1], tailLock=dict(hop=1, identical=True))
    assert version_seams(snapshot, row(2, **{'try': 1})) == dict(revision=3, scope='onward', hop=2, **{'try': 1},
                                                                 head=seams[1], tail=None, tailLock=None)
    spliced = row(1, **{'try': 1, 'head': None, 'tail': None})
    assert version_seams(snapshot, spliced) == facts(spliced)
    assert version_seams(snapshot, row(1, 2)) == dict(revision=2, scope='onward', hop=1)
    assert version_seams(SimpleNamespace(jobs=[]), row(1)) == dict(revision=3, scope='onward', hop=1)
    assert version_seams(snapshot, SimpleNamespace(adapterParameters={'hop': dict(index=1, lead=str(lead.id))}, technicalCheck=None)) is None
    assert version_seams(snapshot, lead) == facts(lead)


@pytest.mark.anyio
async def test_a_board_node_applies_only_the_version_its_final_video_uses(long_board, clip):
    project, runner, _, _ = long_board
    projects, pid, session = project
    serve(runner, Service(clip))
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        await ran(runner, projects, pid, session, hops[1], longVideoScope='hop')
        snapshot = projects.snapshot(pid)
        assets = {asset.id: asset for asset in snapshot.assets}
        old_row = next(result for result in snapshot.results if result.jobId == row_jobs(snapshot, hops[1])[0].id)
        old_final = next(result for result in snapshot.results if result.jobId == leads(snapshot)[0].id)
        for receipt in (apply_version(project, hops[1], assets[old_row.asset.assetId]), select(project, hops[1], old_row),
                        apply_version(project, final, assets[old_final.asset.assetId]), select(project, final, old_final)):
            assert receipt.status == 'rejected' and receipt.issues[0].code == 'h3_long_video_version'
            assert '只能采用当前成片里用到的版本' in receipt.issues[0].message
        receipt = runner.prepare(submit(projects, pid, hops[1], longVideoScope='hop'), session=session)
        assert receipt.status == 'accepted'
        kept = next(result for result in snapshot.results if result.jobId == row_jobs(snapshot, hops[0])[0].id)
        busy = select(project, hops[0], kept)
        assert busy.status == 'rejected' and busy.issues[0].code == 'h3_long_video_board' and '正在生成' in busy.issues[0].message
        assert 'wait for a running board to finish' in localized_error_for_language(
            'en-US', chinese=busy.issues[0].message, status=422, code=busy.issues[0].code)
        set_prompt(project, hops[1], '[Shot 1] 镜头推近 <Picture 1> 中的摊主擦汗。')
        for job_id in receipt.jobIds:
            await runner.recover(str(pid), str(job_id))
        await settled(runner)
        snapshot = projects.snapshot(pid)
        candidate = next(result for result in snapshot.results if result.jobId == row_jobs(snapshot, hops[1])[-1].id)
        spec = next(spec for spec in snapshot.generationSpecs if spec.id == hops[1].binding.objectRef.id)
        assert leads(snapshot)[-1].status == 'succeeded' and spec.currentResultId != candidate.id
        assert select(project, hops[1], candidate).status == 'applied'
        spec = next(spec for spec in projects.snapshot(pid).generationSpecs if spec.id == hops[1].binding.objectRef.id)
        assert spec.currentResultId == candidate.id
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('adopt', ['select', 'apply'])
async def test_undoing_an_adoption_on_a_board_keeps_the_version_its_final_video_uses(long_board, clip, adopt):
    project, runner, _, _ = long_board
    projects, pid, session = project
    serve(runner, Service(clip))
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        receipt = runner.prepare(submit(projects, pid, hops[1], longVideoScope='hop'), session=session)
        assert receipt.status == 'accepted'
        set_prompt(project, final, '按分镜行逐跳生成整条长视频。')
        set_prompt(project, hops[1], '[Shot 1] 镜头推近 <Picture 1> 中的摊主擦汗。')
        for job_id in receipt.jobIds:
            await runner.recover(str(pid), str(job_id))
        await settled(runner)
        snapshot = projects.snapshot(pid)
        assets = {asset.id: asset for asset in snapshot.assets}
        for item, job in ((hops[1], row_jobs(snapshot, hops[1])[-1]), (final, leads(snapshot)[-1])):
            candidate = next(result for result in snapshot.results if result.jobId == job.id)
            assert current_asset(projects.snapshot(pid), item).id != candidate.asset.assetId
            adopted = (select(project, item, candidate) if adopt == 'select'
                       else apply_version(project, item, assets[candidate.asset.assetId]))
            assert adopted.status == 'applied'
            undo = send(projects, pid, 'history.undo', session=session, versions=everything(projects.snapshot(pid)),
                        targetCommandId=adopted.commandId)
            assert undo.status == 'rejected' and undo.issues[0].code == 'h3_long_video_version'
            assert current_asset(projects.snapshot(pid), item).id == candidate.asset.assetId
        history = CreationHistory(projects)
        for item in (final, *hops):
            listed = history.node_versions(pid, item.id)
            assert next(row for row in listed['versions'] if row['asset'].id == listed['currentAssetId'])['longVideo']['inFinal']
    finally:
        await runner.close()


@pytest.mark.anyio
@pytest.mark.parametrize('refuse, fail, code, text', [
    ((409, dict(code='latents_missing', which='tail', message='no latents')), None, 'h3_hop_edit_latents_missing_tail', '下一跳的 latent'),
    (None, dict(code='latents_missing', which='parent', message='no latents'), 'h3_hop_edit_latents_missing_parent', '上一跳的 latent'),
    ((409, dict(code='inconsistent', hop=3, message='hop 3 is not part of a finished chain')), None, 'h3_hop_edit_inconsistent', '第 4 行'),
    ((404, dict(code='not_found', message='no such job')), None, 'h3_hop_edit_not_found', '没有这条任务'),
    ((405, dict(message='Method Not Allowed')), None, 'h3_hop_edit_regen_unsupported', '暂不支持只重做这一跳'),
])
async def test_a_hop_edit_failure_names_its_cause_on_the_final_node_and_the_row(board, clip, refuse, fail, code, text):
    (projects, pid, session), runner, _, _ = board
    serve(runner, Service(clip, refuse=refuse, fail=fail))
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        await ran(runner, projects, pid, session, hops[1], longVideoScope='hop')
        snapshot = projects.snapshot(pid)
        lead, row = leads(snapshot)[-1], row_jobs(snapshot, hops[1])[-1]
        for job in (lead, row):
            assert job.status == 'failed' and job.errorDetails.providerCode == code, job.errorDetails
            assert job.errorDetails.category == 'input' and text in job.errorDetails.message
            assert not job.resumeAllowed and '没有提交成功' not in job.errorDetails.message
        assert (lead.externalTaskId is None) == (refuse is not None)
        assert not blocking_version_jobs(snapshot, final) and not blocking_version_jobs(snapshot, hops[1])
    finally:
        await runner.close()


TEXT_ROWS = [dict(videoPrompt='integrated_multimodal_description: [Shot 1] 夜市面摊开张，柴犬摊主揭开锅盖。'),
             dict(videoPrompt='integrated_multimodal_description: [Shot 1] 面摊继续：柴犬摊主捞面。'),
             dict(videoPrompt='integrated_multimodal_description: [Shot 1] 面摊继续：柴犬摊主收起灯笼。')]


def text_board(tmp_path, **extra):
    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(projects.local.repository)
    video = saved_t2va(configs)
    receipt = send(projects, pid, 'longVideo.createBoard', session=session, title='夜市', videoModelConfigId=video['id'],
                   aspectRatio='9:16', rows=TEXT_ROWS, **extra)
    assert receipt.status == 'applied', receipt
    return project, CreationGeneration(projects, configs), video


def test_a_text_only_board_holds_one_hop_node_per_row_and_fixes_its_seed(tmp_path):
    (projects, pid, _), _, video = text_board(tmp_path, seed=11602951, locale='en-US')
    snapshot, final, hops = nodes(projects, pid)
    specs = {spec.id: spec for spec in snapshot.generationSpecs}
    lead = specs[final.binding.objectRef.id]
    assert lead.parameters.seed == 11602951 and lead.parameters.aspectRatio == '9:16'
    assert lead.parameters.durationSeconds == pytest.approx(board_seconds(3, False))
    assert lead.prompt == "Generates the whole video from the rows below, one hop per row: each row's video prompt describes its hop."
    for hop, row in zip(hops, TEXT_ROWS):
        assert [item.kind for item in snapshot.canvasItems if item.parentId == hop.parentId] == ['video']
        spec = specs[hop.binding.objectRef.id]
        assert spec.prompt == row['videoPrompt'] and str(spec.modelConfigId) == video['id'] and spec.parameters.seed is None
    assert [spec.parameters.durationSeconds for spec in (specs[hop.binding.objectRef.id] for hop in hops)] == [
        row_seconds(0, False), row_seconds(1, False), row_seconds(2, False)]
    assert not snapshot.references and not [asset for asset in snapshot.assets if asset.kind == 'text']
    assert 'seed' not in LongVideoBoardCreate.model_validate(dict(title='a', videoModelConfigId=video['id'], rows=TEXT_ROWS)).model_dump()


@pytest.mark.parametrize('extra, text', [
    (dict(rows=[dict(videoPrompt='a', imagePrompt='夜市全景')]), '纯文本长视频板只写每一行的视频提示词'),
    (dict(characterPrompt='柴犬设定图'), '纯文本长视频板只写每一行的视频提示词'),
    (dict(aspectRatio='4:3'), '不支持 4:3 画幅'),
])
def test_a_text_only_board_takes_no_pictures_and_three_canvases(tmp_path, extra, text):
    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(projects.local.repository)
    video = saved_t2va(configs)
    image = configs.save('image', 'https://ark.test', 'image', 'key')
    payload = {**dict(title='夜市', videoModelConfigId=video['id'], imageModelConfigId=image['id'], rows=TEXT_ROWS), **extra}
    receipt = send(projects, pid, 'longVideo.createBoard', session=session, **payload)
    assert receipt.status == 'rejected' and receipt.issues[0].code == 'h3_long_video_board' and text in receipt.issues[0].message
    # The board is refused before any prompt card is written.
    assert not projects.snapshot(pid).assets and not projects.snapshot(pid).canvasItems
    english = localized_error_for_language('en-US', chinese=receipt.issues[0].message, status=422, code='h3_long_video_board')
    assert 't2va-long board has video prompts only' in english


def test_a_board_needs_a_long_video_model(tmp_path):
    project = new_project(tmp_path)
    projects, pid, session = project
    plain = ModelConfigs(projects.local.repository).save('video', 'http://127.0.0.1:8190/v1', 'plain-video', '',
                                                         connection_type='self_hosted', protocol='vllm_omni', video_adapter='standard')
    image = ModelConfigs(projects.local.repository).save('image', 'https://ark.test', 'image', 'key')
    for model_id in (plain['id'], str(uuid4())):
        receipt = send(projects, pid, 'longVideo.createBoard', session=session, title='夜市', videoModelConfigId=model_id,
                       imageModelConfigId=image['id'], rows=[dict(videoPrompt='a', imagePrompt='夜市全景')])
        assert receipt.status == 'rejected' and 'ref2va-long（全能参考）或 t2va-long（纯文本）' in receipt.issues[0].message
    assert not projects.snapshot(pid).assets


@pytest.mark.anyio
async def test_a_text_only_board_runs_and_edits_hops_without_images(tmp_path, clip):
    project, runner, _ = text_board(tmp_path, seed=11602951)
    projects, pid, session = project
    service = Service(clip)
    serve(runner, service)
    try:
        _, final, hops = nodes(projects, pid)
        await ran(runner, projects, pid, session, final)
        snapshot, final, hops = nodes(projects, pid)
        first, = leads(snapshot)
        assert first.status == 'succeeded' and first.adapterParameters['seed'] == 11602951
        created = service.jobs[first.externalTaskId]
        assert not created['images'] and (created['fields']['seed'], created['fields']['aspect_ratio']) == ('11602951', '9:16')
        assert [set(segment) for segment in created['board']['segments']] == [{'duration', 'prompt'}] * 3
        assert [segment['prompt'] for segment in created['board']['segments']] == [row['videoPrompt'] for row in TEXT_ROWS]
        assert all(job.status == 'succeeded' for job in snapshot.jobs) and len(snapshot.jobs) == 4

        set_prompt(project, hops[1], TEXT_ROWS[1]['videoPrompt'] + ' 柴犬摊主转了一圈。')
        before = len(service.calls)
        receipt = await ran(runner, projects, pid, session, hops[1], longVideoScope='hop', longVideoSeed='keep')
        posts = [request for request in service.calls[before:] if request.method == 'POST']
        assert len(receipt.jobIds) == 2 and [request.url.path.rsplit('/', 1)[1] for request in posts] == ['regen']
        second = leads(projects.snapshot(pid))[-1]
        assert json.loads(posts[0].content) == {'hop': 1, 'key': second.id.hex, 'seed': 'keep',
                                                'prompt': TEXT_ROWS[1]['videoPrompt'] + ' 柴犬摊主转了一圈。'}
        assert second.status == 'succeeded' and facts(second)['scope'] == 'hop'

        before = len(service.calls)
        await ran(runner, projects, pid, session, hops[1])
        posts = [request for request in service.calls[before:] if request.method == 'POST']
        assert [request.url.path.rsplit('/', 1)[1] for request in posts] == ['reroll']
        body = json.loads(posts[0].content)
        assert set(body) == {'hop', 'key', 'prompts'} and sorted(body['prompts']) == ['1', '2']
        snapshot, final, hops = nodes(projects, pid)
        assert [len(row_jobs(snapshot, item)) for item in hops] == [1, 3, 2]
        # The fixed seed belongs to new runs; regenerating a row keeps the service job's seed.
        assert {lead.adapterParameters['seed'] for lead in leads(snapshot)} == {11602951}
    finally:
        await runner.close()


def test_a_text_only_row_takes_no_pictures(tmp_path):
    project, runner, _ = text_board(tmp_path)
    projects, pid, session = project
    picture_asset = CreationToolAssets(projects).import_file(str(pid), str(uuid4()), 'shot.png', picture('red'), session)
    _, final, hops = nodes(projects, pid)
    connect(project, hops[0], place(project, hops[0].parentId, picture_asset, '分镜图'))
    # The shared rules refuse the picture on the row's spec before any job exists ...
    receipt = runner.prepare(submit(projects, pid, final), session=session)
    assert receipt.status == 'rejected' and not projects.snapshot(pid).jobs
    assert (receipt.issues[0].code, receipt.issues[0].objectId) == ('invalid_input', hops[0].binding.objectRef.id)
    # ... and the adapter sends a text-only service no picture even for a row job accepted earlier.
    row = dict(kind='video', projectId=str(pid), prompt='夜市', referenceIds=[picture_asset['id']], videoMode='reference',
               parameters=dict(hop=dict(index=0, hasVideo=False)))
    with pytest.raises(ProjectError) as error:
        GenerationProviders(runner.store).prepare_inputs(str(pid), row, saved_t2va(runner.configs))
    assert error.value.code == 'h3_long_video_board' and '只接受文本参考' in str(error.value)


def test_a_full_reference_board_fixes_its_seed_on_new_runs_only(tmp_path):
    project = new_project(tmp_path)
    configs = ModelConfigs(project[0].local.repository)
    create(project, configs, [dict(videoPrompt=row['videoPrompt']) for row in ROWS], seed=7)
    projects, pid, session = project
    snapshot, final, _ = nodes(projects, pid)
    spec = next(spec for spec in snapshot.generationSpecs if spec.id == final.binding.objectRef.id)
    assert spec.parameters.seed == 7
    runner = CreationGeneration(projects, configs)
    item, = runner.precheck(snapshot, (spec.id,))['items']
    assert item['ready'], item['issues']
