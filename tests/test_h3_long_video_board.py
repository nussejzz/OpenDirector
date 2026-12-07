"""Long-video boards: one row per hop, a lead job per run and one job per regenerated row; HTTP is mocked."""
from io import BytesIO
import json
import re
from uuid import uuid4

import httpx
from PIL import Image
import pytest

from opendirector.application.creation_canvas import asset_ref
from opendirector.application.creation_generation import CreationGeneration
from opendirector.application.creation_tool_assets import CreationToolAssets
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.h3_long_video import board_seconds, row_seconds
from opendirector.infrastructure.model_configs import ModelConfigs
from opendirector.integrations.providers import GenerationProviders
from generation_helpers import new_project, settled
from test_creation_canvas_service import send, ver
from test_h3_long_video import clip, form_parts, saved  # noqa: F401  (clip is a fixture)


pytestmark = pytest.mark.cpu


@pytest.fixture
def anyio_backend():
    return 'asyncio'


class Service:
    """The long-video service: each poll finishes one hop; a re-roll key names the revision it made."""

    def __init__(self, clip, *, reject_create=False):
        self.jobs, self.calls, self.clip, self.reject_create = {}, [], clip, reject_create

    def handle(self, request):
        self.calls.append(request)
        path, method = request.url.path, request.method
        if method == 'POST' and path == '/api/jobs':
            if self.reject_create:
                return httpx.Response(400, json={'error': {'message': 'bad request'}})
            parts = form_parts(request)
            fields = {name: data.decode() for name, filename, data in parts if filename is None}
            board = json.loads(fields['storyboard'])
            images = [data for name, filename, data in parts if name == 'images']
            self.jobs.setdefault(fields['id'], dict(
                id=fields['id'], status='queued', revision=1, rerolls=[], fields=fields, board=board, images=images,
                hops=[dict(i=k, status='queued', tries=[], done={}) for k in range(len(board['segments']))]))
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
        if method == 'GET' and rest.startswith('/hops/'):
            return httpx.Response(200, content=self.clip)
        if method == 'GET' and rest.startswith('/file/final_v'):
            return httpx.Response(200, content=self.clip)
        pytest.fail(f'unexpected request {method} {path}')

    def downloads(self):
        return [str(request.url).split('/api/jobs/', 1)[1] for request in self.calls
                if request.method == 'GET' and ('/hops/' in request.url.path or '/file/' in request.url.path)]

    @staticmethod
    def step(job):
        if job['status'] not in {'queued', 'running'}:
            return
        job['status'] = 'running'
        slot = next((slot for slot in job['hops'] if slot['status'] == 'queued'), None)
        if slot is None:
            job.update(status='completed', final=f'final_v{job["revision"]}.mp4')
            return
        attempt = len(slot['tries'])
        slot['tries'].append(dict(r=attempt, rev=job['revision']))
        slot['done'][str(job['revision'])] = attempt
        slot['status'] = 'completed'


def picture(color):
    output = BytesIO()
    Image.new('RGB', (64, 36), color).save(output, 'PNG')
    return output.getvalue()


ROWS = [dict(imagePrompt='夜市面摊全景', videoPrompt='[Shot 1] <Picture 1> 里的面摊开张，摊主揭开锅盖。'),
        dict(imagePrompt='摊主特写', videoPrompt='[Shot 1] 镜头推近 <Picture 1> 中的摊主捞面。')]


def create(project, configs, rows, **extra):
    projects, pid, session = project
    video = saved(configs)
    image = configs.save('image', 'https://ark.test', 'image', 'key')
    receipt = send(projects, pid, 'longVideo.createBoard', session=session, title='夜市', videoModelConfigId=video['id'],
                   imageModelConfigId=image['id'], aspectRatio='9:16', rows=rows, **extra)
    assert receipt.status == 'applied', receipt
    return video


def place(project, row_id, value, title):
    """Put an imported picture into a row as a material node."""
    projects, pid, session = project
    asset = next(asset for asset in projects.snapshot(pid).assets if str(asset.id) == value['id'])
    item_id = uuid4()
    assert send(projects, pid, 'canvas.show', session=session, item=dict(
        id=item_id, projectId=pid, kind='image', title=title, parentId=row_id,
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


@pytest.fixture
def board(tmp_path):
    """A board whose rows have no storyboard prompts; each row's own picture is connected to its hop node."""
    project = new_project(tmp_path)
    projects, pid, session = project
    configs = ModelConfigs(projects.local.repository)
    video = create(project, configs, [dict(videoPrompt=row['videoPrompt']) for row in ROWS])
    tools = CreationToolAssets(projects)
    pictures = [tools.import_file(str(pid), str(uuid4()), f'shot{n}.png', picture(color), session)
                for n, color in enumerate(('red', 'blue', 'green'))]
    _, _, hops = nodes(projects, pid)
    for hop, value in zip(hops, pictures):
        connect(project, hop, place(project, hop.parentId, value, '分镜图'))
    return project, CreationGeneration(projects, configs), video, pictures


def nodes(projects, pid):
    snapshot = projects.snapshot(pid)
    groups = {item.id: item for item in snapshot.canvasItems if item.kind == 'group'}
    final = next(item for item in snapshot.canvasItems if item.kind == 'video' and groups[item.parentId].longVideo.role == 'board')
    hops = sorted((item for item in snapshot.canvasItems if item.kind == 'video' and groups[item.parentId].longVideo.role == 'row'),
                  key=lambda item: groups[item.parentId].longVideo.hop)
    return snapshot, final, hops


def submit(projects, pid, item):
    snapshot = projects.snapshot(pid)
    item = next(value for value in snapshot.canvasItems if value.id == item.id)
    spec = next(spec for spec in snapshot.generationSpecs if spec.id == item.binding.objectRef.id)
    return parse_command(dict(commandId=uuid4(), projectId=pid, type='generation.submit',
                              expectedVersions=[ver('generation_spec', spec), ver('canvas_item', item)],
                              payload=dict(specId=spec.id, expectedSpecRevision=spec.revision, originItemId=item.id)))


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
