"""Long-video boards: rows of hops that one long-video service job generates.

A board group holds the final-video node and one row group per hop. A row holds
that hop's storyboard images and its hop node, whose prompt and connected images
describe the hop. On a text-only board (the t2va-long model) a row holds only its
hop node, and its prompt alone describes the hop. Generating the final node runs every row as a new service job.
Generating a row's hop node regenerates that hop and every later one on the
board's latest service job, because each hop continues from the one before it,
or only that hop, locked to the hops before and after it.

One accepted submission therefore creates a lead job, which drives the service
and delivers the final video to the final node, and one job per regenerated row,
which delivers that hop's clip to its node as soon as the service finishes it.
"""
from dataclasses import dataclass
from uuid import UUID, uuid5

from opendirector.domain.creation.canvas import media_card_size
from opendirector.domain.creation.commands import parse_command
from opendirector.domain.creation.generation import Job
from opendirector.domain.creation.validation import ContractError
from opendirector.domain.h3_long_video import (H3_LONG_VIDEO_PROFILES, board_seconds, long_video_ratios, row_seconds,
                                               service_attempt, text_only)
from opendirector.domain.projects import ProjectError

ACTIVE = {'queued', 'running'}


@dataclass(frozen=True)
class BoardRow:
    hop: int
    itemId: UUID
    specId: UUID


@dataclass(frozen=True)
class BoardRun:
    boardId: UUID
    itemId: UUID
    specId: UUID
    rows: tuple[BoardRow, ...]
    fromHop: int
    previous: Job | None
    scope: str = 'onward'

    @property
    def fresh(self):
        return self.previous is None

    @property
    def regenerated(self):
        return self.rows[self.fromHop:self.fromHop + 1] if self.scope == 'hop' else self.rows[self.fromHop:]


@dataclass(frozen=True)
class BoardMember:
    finalId: UUID
    finalSpecId: UUID
    hop: int | None


def _error(message, object_id):
    return ContractError('h3_long_video_board', message, object_id)


def _spec_id(item):
    binding = item.binding
    if binding.role == 'generation':
        return binding.objectRef.id
    if binding.role == 'empty' and binding.draftSpec is not None:
        return binding.draftSpec.id
    return None


def _marker(item):
    return getattr(item, 'longVideo', None) if item is not None and item.kind == 'group' else None


def row_context(snapshot, item):
    """Where a hop node sits on its board, with the previous hop's prompt that it continues."""
    items = {value.id: value for value in snapshot.canvasItems if value.visible}
    group = items.get(item.parentId)
    marker = _marker(group)
    if item.kind != 'video' or marker is None or marker.role != 'row':
        return None
    rows = {value.longVideo.hop: value for value in items.values()
            if _marker(value) and value.longVideo.role == 'row' and value.parentId == group.parentId}
    previous = None
    if marker.hop - 1 in rows:
        node = next((value for value in items.values() if value.parentId == rows[marker.hop - 1].id and value.kind == 'video'
                     and _spec_id(value)), None)
        spec = next((value for value in snapshot.generationSpecs if node and value.id == _spec_id(node)), None)
        previous = spec.prompt[-6000:] if spec else None
    return dict(hop=marker.hop + 1, rows=len(rows), continues=marker.hop > 0, previousPrompt=previous)


def _leads(snapshot, final_spec):
    return [job for job in snapshot.jobs if job.inputSnapshot.spec.id == final_spec and 'board' in job.adapterParameters]


def board_run(snapshot, spec_id, origin_id=None, scope=None):
    """The board run a submission starts, or None when the node is not on a board."""
    items = {item.id: item for item in snapshot.canvasItems if item.visible}
    owner = items.get(origin_id) if origin_id else next(
        (item for item in items.values() if item.kind == 'video' and _spec_id(item) == spec_id), None)
    parent = items.get(owner.parentId) if owner is not None else None
    marker = _marker(parent)
    if owner is None or owner.kind != 'video' or _spec_id(owner) != spec_id or marker is None:
        if scope is not None:
            raise ContractError('h3_long_video_scope', '只有长视频分镜行可以选择重做范围。', origin_id or spec_id)
        return None
    board = parent if marker.role == 'board' else items.get(parent.parentId)
    if _marker(board) is None or board.longVideo.role != 'board':
        raise _error('分镜行必须放在长视频分镜板里。', parent.id)
    children = [item for item in items.values() if item.parentId == board.id]
    finals = [item for item in children if item.kind == 'video' and _spec_id(item)]
    if len(finals) != 1:
        raise _error('长视频分镜板里需要恰好一个成片视频节点。', board.id)
    final = finals[0]
    rows = []
    for group in sorted((item for item in children if _marker(item) and item.longVideo.role == 'row'),
                        key=lambda item: item.longVideo.hop):
        hops = [item for item in items.values() if item.parentId == group.id and item.kind == 'video' and _spec_id(item)]
        if len(hops) != 1:
            raise _error(f'第 {group.longVideo.hop + 1} 行需要恰好一个视频生成节点。', group.id)
        rows.append(BoardRow(group.longVideo.hop, hops[0].id, _spec_id(hops[0])))
    if not rows or [row.hop for row in rows] != list(range(len(rows))):
        raise _error('分镜行须从第 1 行起连续编号。', board.id)
    if owner.id == final.id:
        from_hop = 0
    elif marker.role == 'row' and rows[marker.hop].itemId == owner.id:
        from_hop = marker.hop
    else:
        raise _error('长视频分镜板里只有成片节点和每行的视频节点可以生成视频。', owner.id)
    if owner.id == final.id and scope == 'hop':
        raise ContractError('h3_long_video_scope', '成片节点会整条重新生成；要只改一跳，请生成那一行的视频节点。', owner.id)
    final_spec = _spec_id(final)
    leads = _leads(snapshot, final_spec)
    if any(job.status in ACTIVE for job in leads):
        raise _error('这条长视频正在生成，请等它完成或先取消。', final.id)
    previous = None
    if owner.id != final.id:
        submitted = [job for job in leads if job.externalTaskId]
        previous = max(submitted, key=lambda job: job.createdAt) if submitted else None
        if previous is None and (from_hop or scope == 'hop'):
            raise _error('请先生成整条长视频，再从某一跳重新生成。', owner.id)
        if previous is not None and previous.adapterParameters['board']['count'] != len(rows):
            raise _error('分镜行数量已变化，请从成片节点重新生成整条长视频。', owner.id)
    return BoardRun(board.id, final.id, final_spec, tuple(rows), from_hop, previous, scope or 'onward')


def board_member(snapshot, item):
    """The board a final or hop video node belongs to, or None for any other node."""
    items = {value.id: value for value in snapshot.canvasItems if value.visible}
    if item is None or item.kind != 'video' or _spec_id(item) is None:
        return None
    parent = items.get(item.parentId)
    marker = _marker(parent)
    if marker is None:
        return None
    board = parent if marker.role == 'board' else items.get(parent.parentId)
    if _marker(board) is None or board.longVideo.role != 'board':
        return None
    finals = [value for value in items.values() if value.parentId == board.id and value.kind == 'video' and _spec_id(value)]
    if len(finals) != 1 or marker.role == 'board' and finals[0].id != item.id:
        return None
    return BoardMember(finals[0].id, _spec_id(finals[0]), marker.hop if marker.role == 'row' else None)


def board_busy(snapshot, member):
    return any(job.status in ACTIVE for job in _leads(snapshot, member.finalSpecId))


def job_revision(job):
    """The service-job revision a board job ran in."""
    return (service_attempt(job.externalTaskId)[1] or 1) if job.externalTaskId else None


def _long_video_facts(job):
    facts = job.technicalCheck.facts.get('h3LongVideo') if job and job.technicalCheck else None
    return facts if isinstance(facts, dict) else {}


def version_seams(snapshot, job):
    """A board job's seam facts; a row that finished before its revision was spliced reads that run's lead."""
    facts = _long_video_facts(job)
    hop = job.adapterParameters.get('hop')
    if not isinstance(hop, dict) or 'head' in facts or 'tail' in facts:
        return facts or None
    lead = _long_video_facts(next((value for value in snapshot.jobs if str(value.id) == hop.get('lead')), None))
    seams, lock = lead.get('seams'), lead.get('tailLock')
    if not isinstance(seams, list) or facts.get('revision') is None or lead.get('revision') != facts['revision']:
        return facts or None
    index = hop['index']
    return {**facts, 'head': next((seam for seam in seams if seam.get('hop') == index), None),
            'tail': next((seam for seam in seams if seam.get('hop') == index + 1), None),
            'tailLock': lock if isinstance(lock, dict) and lock.get('hop') == index else None}


def board_version_in_final(snapshot, member, job):
    """Whether a job's result is the version the board's current final video uses.

    The current final video is the latest succeeded lead's. A row's version is in it
    when it is the same hop try that lead's revision spliced.
    """
    succeeded = [lead for lead in _leads(snapshot, member.finalSpecId) if lead.status == 'succeeded' and lead.externalTaskId]
    if job is None or not succeeded:
        return False
    latest = max(succeeded, key=lambda lead: lead.createdAt)
    if member.hop is None:
        return job.id == latest.id
    hop = job.adapterParameters.get('hop')
    tries = _long_video_facts(latest).get('tries')
    chosen = _long_video_facts(job).get('try')
    return (isinstance(hop, dict) and hop.get('index') == member.hop and hop.get('job') == latest.adapterParameters['board']['job']
            and isinstance(tries, list) and member.hop < len(tries) and chosen is not None and chosen == tries[member.hop])


def check_board_adoption(snapshot, item, job):
    """Refuse adopting a board node's version other than the one its current final video uses."""
    member = board_member(snapshot, item)
    if member is None:
        return
    if board_busy(snapshot, member):
        raise _error('长视频正在生成，请等它完成后再采用版本。', item.id)
    if not board_version_in_final(snapshot, member, job):
        raise ContractError('h3_long_video_version', '长视频的成片和分镜行跟随长视频任务：只能采用当前成片里用到的版本；'
                            '其他版本可以预览、对比或导出，单跳编辑暂不能撤回。', item.id)


PAD, GAP, HEADER = 24, 40, 56
TEXT_CARD = (320, 200)
TITLES = {
    'zh-CN': dict(final='成片', row='分镜 {n} · {t0:.1f}–{t1:.1f} 秒', text='分镜 {n} 图片提示词', image='分镜 {n} 分镜图',
                  hop='第 {n} 跳视频', sheet_text='角色设定图提示词', sheet_image='角色设定图', note='按下方分镜行逐跳生成整条长视频：每一行的视频提示词和连到它的分镜图决定那一跳。',
                  note_text='按下方分镜行逐跳生成整条长视频：每一行的视频提示词决定那一跳。'),
    'en-US': dict(final='Final video', row='Shot {n} · {t0:.1f}–{t1:.1f} s', text='Shot {n} image prompt',
                  image='Shot {n} storyboard image', hop='Hop {n} video', sheet_text='Character sheet prompt',
                  sheet_image='Character sheet',
                  note='Generates the whole video from the rows below, one hop per row: each row\'s video prompt and the images connected to it.',
                  note_text='Generates the whole video from the rows below, one hop per row: each row\'s video prompt describes its hop.'),
}
NOTES = {'note', 'note_text'}


def _media_card(kind, ratio, edge):
    width, height = map(int, ratio.split(':'))
    return media_card_size(kind, width, height, edge, edge)


def _reference(project_id, key, target_spec_id, source_id, order=0):
    return dict(id=key, projectId=project_id, targetSpecId=target_spec_id, binding='follow_current',
                source=dict(objectType='canvas_item', id=source_id), order=order)


def _text_card(project_id, item_id, title, parent_id, position, asset):
    return dict(type='canvas.show', payload=dict(item=dict(
        id=item_id, projectId=project_id, kind='text', title=title, parentId=parent_id, position=position,
        width=TEXT_CARD[0], height=TEXT_CARD[1],
        binding=dict(role='material', objectRef=dict(assetId=asset.id, kind='text', fingerprint=asset.fingerprint,
                                                     revision=asset.revision)))))


def _image_node(project_id, command_id, key, title, parent_id, position, size, model_id, ratio, sources):
    """An image node prompted by its text card, editing from the pictures it lists after it."""
    spec_id, item_id = uuid5(command_id, f'{key}-spec'), uuid5(command_id, key)
    return item_id, dict(type='canvas.createGeneration', payload=dict(
        spec=dict(id=spec_id, projectId=project_id, kind='image', purpose='generation', modelConfigId=model_id, prompt='',
                  parameters=dict(aspectRatio=ratio)),
        item=dict(id=item_id, projectId=project_id, kind='image', title=title, parentId=parent_id, position=position,
                  width=size[0], height=size[1], binding=dict(role='generation', objectRef=dict(objectType='generation_spec', id=spec_id))),
        references=[_reference(project_id, uuid5(command_id, f'{key}-ref-{order}'), spec_id, source, order)
                    for order, source in enumerate(sources)]))


def _board_position(snapshot, payload):
    if payload.position is not None:
        return dict(x=payload.position.x, y=payload.position.y)
    top = [item for item in snapshot.canvasItems if item.visible and item.parentId is None]
    if not top:
        return dict(x=80, y=80)
    return dict(x=min(item.position.x for item in top), y=max(item.position.y + item.height for item in top) + 120)


def _check_workflow(payload, model):
    """The model decides the board: Ref2VA rows take storyboard images, text-only rows take a prompt alone."""
    if model is None or model.get('protocol') != 'h3_long_video' or model.get('modelId') not in H3_LONG_VIDEO_PROFILES:
        raise _error('长视频分镜板的成片节点须使用 H3 长视频模型：ref2va-long（全能参考）或 t2va-long（纯文本）。', None)
    if payload.aspectRatio not in long_video_ratios(model['modelId']):
        raise _error(f'所选长视频模型不支持 {payload.aspectRatio} 画幅，可选 {"、".join(long_video_ratios(model["modelId"]))}。', None)
    if text_only(model['modelId']) and (payload.characterPrompt or payload.referenceItemIds or any(row.imagePrompt for row in payload.rows)):
        raise _error('纯文本长视频板只写每一行的视频提示词：不建角色设定图和分镜图，成片节点也不引用参考视频或音频。', None)


def board_operations(snapshot, payload, command_id, text_assets, model):
    """The atomic canvas operations that lay out a new board for its video model's configuration."""
    _check_workflow(payload, model)
    textual = text_only(model['modelId'])
    project_id = snapshot.project.id
    items = {item.id: item for item in snapshot.canvasItems if item.visible}
    sources = [items.get(item_id) for item_id in payload.referenceItemIds]
    if any(item is None or item.kind not in {'video', 'audio'} for item in sources):
        raise _error('成片节点只能引用画布上的视频或音频节点。', None)
    if sum(item.kind == 'video' for item in sources) > 1 or sum(item.kind == 'audio' for item in sources) > 3:
        raise _error('成片节点最多引用 1 段参考视频和 3 段音频。', None)
    has_video = any(item.kind == 'video' for item in sources)
    text = TITLES[payload.locale]
    ratio = payload.aspectRatio
    image_card, hop_card, final_card = (_media_card('image', ratio, 280), _media_card('video', ratio, 360),
                                        _media_card('video', ratio, 480))
    has_images = any(row.imagePrompt for row in payload.rows)
    hop_x = PAD + (TEXT_CARD[0] + GAP + image_card[0] + GAP if has_images else 0)
    row_size = (hop_x + hop_card[0] + PAD, HEADER + max(TEXT_CARD[1] if has_images else 0, image_card[1] if has_images else 0, hop_card[1]) + PAD)
    sheet_card = _media_card('image', '16:9', 320)
    header = max(final_card[1], TEXT_CARD[1], sheet_card[1] if payload.characterPrompt else 0)
    first_row = HEADER + header + GAP
    board_id = uuid5(command_id, 'board')
    final_spec = uuid5(command_id, 'final-spec')
    final_id = uuid5(command_id, 'final')
    video_parameters = dict(videoMode='reference', aspectRatio=ratio)
    # A fixed seed belongs to the final node: every new run of the whole video starts from it.
    final_parameters = {**video_parameters, 'durationSeconds': board_seconds(len(payload.rows), has_video),
                        **({'seed': payload.seed} if payload.seed is not None else {})}
    header_width = final_card[0] + (GAP + TEXT_CARD[0] + GAP + sheet_card[0] if payload.characterPrompt else 0)
    operations = [
        dict(type='canvas.show', payload=dict(positionSpace='canvas', item=dict(
            id=board_id, projectId=project_id, kind='group', title=payload.title, position=_board_position(snapshot, payload),
            width=PAD + max(row_size[0], header_width) + PAD, height=first_row + len(payload.rows) * (row_size[1] + GAP) + PAD,
            longVideo=dict(role='board')))),
        dict(type='canvas.createGeneration', payload=dict(
            spec=dict(id=final_spec, projectId=project_id, kind='video', purpose='generation', modelConfigId=payload.videoModelConfigId,
                      prompt=text['note_text' if textual else 'note'], parameters=final_parameters),
            item=dict(id=final_id, projectId=project_id, kind='video', title=text['final'], parentId=board_id,
                      position=dict(x=PAD, y=HEADER), width=final_card[0], height=final_card[1],
                      binding=dict(role='generation', objectRef=dict(objectType='generation_spec', id=final_spec))),
            references=[_reference(project_id, uuid5(command_id, f'final-ref-{index}'), final_spec, item.id, index)
                        for index, item in enumerate(sources)])),
    ]
    # Every row's image and hop node refer to one character sheet, so each hop shows the same people.
    sheet = None
    if payload.characterPrompt:
        card_id = uuid5(command_id, 'sheet-text')
        x = PAD + final_card[0] + GAP
        operations.append(_text_card(project_id, card_id, text['sheet_text'], board_id, dict(x=x, y=HEADER), text_assets['sheet']))
        sheet, operation = _image_node(project_id, command_id, 'sheet-image', text['sheet_image'], board_id,
                                       dict(x=x + TEXT_CARD[0] + GAP, y=HEADER), sheet_card, payload.imageModelConfigId, '16:9',
                                       [card_id])
        operations.append(operation)
    previous = None
    start = 0.0
    for hop, row in enumerate(payload.rows):
        seconds = row_seconds(hop, has_video)
        names = {key: value.format(n=hop + 1, t0=start, t1=start + seconds) for key, value in text.items() if key not in NOTES}
        start += seconds
        row_id = uuid5(command_id, f'row-{hop}')
        operations.append(dict(type='canvas.show', payload=dict(item=dict(
            id=row_id, projectId=project_id, kind='group', title=row.title or names['row'], parentId=board_id,
            position=dict(x=PAD, y=first_row + hop * (row_size[1] + GAP)), width=row_size[0], height=row_size[1],
            longVideo=dict(role='row', hop=hop)))))
        pictures = [sheet] if sheet else []
        if row.imagePrompt:
            card_id = uuid5(command_id, f'row-{hop}-text')
            operations.append(_text_card(project_id, card_id, names['text'], row_id, dict(x=PAD, y=HEADER), text_assets[hop]))
            # A keyframe edits from the sheet and the keyframe before it, so the storyboard carries on row to row.
            image_id, operation = _image_node(
                project_id, command_id, f'row-{hop}-image', names['image'], row_id, dict(x=PAD + TEXT_CARD[0] + GAP, y=HEADER),
                image_card, payload.imageModelConfigId, ratio, [card_id, *pictures, *([previous] if previous else [])])
            operations.append(operation)
            pictures.append(image_id)
            previous = image_id
        hop_spec = uuid5(command_id, f'row-{hop}-hop-spec')
        operations.append(dict(type='canvas.createGeneration', payload=dict(
            spec=dict(id=hop_spec, projectId=project_id, kind='video', purpose='generation', modelConfigId=payload.videoModelConfigId,
                      prompt=row.videoPrompt, parameters={**video_parameters, 'durationSeconds': seconds}),
            item=dict(id=uuid5(command_id, f'row-{hop}-hop'), projectId=project_id, kind='video', title=names['hop'], parentId=row_id,
                      position=dict(x=hop_x, y=HEADER), width=hop_card[0], height=hop_card[1],
                      binding=dict(role='generation', objectRef=dict(objectType='generation_spec', id=hop_spec))),
            references=[_reference(project_id, uuid5(command_id, f'row-{hop}-hop-ref-{order}'), hop_spec, source, order)
                        for order, source in enumerate(pictures)])))
    return operations


def _video_model(projects, config_id):
    from opendirector.ports.gateway import gateway
    try:
        return gateway().models(projects.local.repository).resolve(str(config_id), 'video')
    except ProjectError:
        return None


def create_board(projects, command, *, session=None, source='ui'):
    """Write each row's image prompt as a text asset, then lay out the board in one commit."""
    from opendirector.application.creation_assets import CreationAssets
    from opendirector.application.creation_canvas import CreationCanvas
    replay = projects.replay(command)
    if replay is not None:
        return replay
    payload = command.payload
    model = _video_model(projects, payload.videoModelConfigId)
    texts = {hop: (f'shot_{hop + 1:02d}_image_prompt.txt', row.imagePrompt) for hop, row in enumerate(payload.rows) if row.imagePrompt}
    if payload.characterPrompt:
        texts['sheet'] = ('character_sheet_prompt.txt', payload.characterPrompt)
    try:
        _check_workflow(payload, model)
    except ContractError:
        texts = {}  # The commit refuses this board; write no prompts for it first.
    written = {}
    for key, (name, body) in texts.items():
        # Derived command IDs make a retried board reuse the prompts it already wrote.
        write = parse_command(dict(commandId=uuid5(command.commandId, f'text-{key}'), projectId=command.projectId,
                                   type='asset.writeText', payload=dict(name=name, text=body)))
        receipt = CreationAssets(projects).write_text(write, session=session, source=source)
        if receipt.status == 'rejected':
            raise ProjectError(receipt.issues[0].message, 422, code=receipt.issues[0].code)
        written[key] = next(change.id for change in receipt.changed if change.objectType == 'asset')

    def accept(before):
        assets = {key: next(asset for asset in before.assets if asset.id == asset_id) for key, asset_id in written.items()}
        batch = parse_command(dict(commandId=command.commandId, projectId=command.projectId, type='creation.batch',
                                   payload=dict(operations=board_operations(before, payload, command.commandId, assets, model))))
        return CreationCanvas(projects).apply(before, batch)

    return projects.commit(command, accept, session=session, source=source)
