"""Long-video boards: rows of hops that one long-video service job generates.

A board group holds the final-video node and one row group per hop. A row holds
that hop's storyboard images and its hop node, whose prompt and connected images
describe the hop. Generating the final node runs every row as a new service job.
Generating a row's hop node regenerates that hop and every later one on the
board's latest service job, because each hop continues from the one before it.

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
from opendirector.domain.h3_long_video import board_seconds, row_seconds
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

    @property
    def fresh(self):
        return self.previous is None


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


def board_run(snapshot, spec_id, origin_id=None):
    """The board run a submission starts, or None when the node is not on a board."""
    items = {item.id: item for item in snapshot.canvasItems if item.visible}
    owner = items.get(origin_id) if origin_id else next(
        (item for item in items.values() if item.kind == 'video' and _spec_id(item) == spec_id), None)
    if owner is None or owner.kind != 'video' or _spec_id(owner) != spec_id:
        return None
    parent = items.get(owner.parentId)
    marker = _marker(parent)
    if marker is None:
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
    final_spec = _spec_id(final)
    leads = [job for job in snapshot.jobs if job.inputSnapshot.spec.id == final_spec and 'board' in job.adapterParameters]
    if any(job.status in ACTIVE for job in leads):
        raise _error('这条长视频正在生成，请等它完成或先取消。', final.id)
    previous = None
    if owner.id != final.id:
        submitted = [job for job in leads if job.externalTaskId]
        previous = max(submitted, key=lambda job: job.createdAt) if submitted else None
        if previous is None and from_hop:
            raise _error('请先生成整条长视频，再从某一跳重新生成。', owner.id)
        if previous is not None and previous.adapterParameters['board']['count'] != len(rows):
            raise _error('分镜行数量已变化，请从成片节点重新生成整条长视频。', owner.id)
    return BoardRun(board.id, final.id, final_spec, tuple(rows), from_hop, previous)


PAD, GAP, HEADER = 24, 40, 56
TEXT_CARD = (320, 200)
TITLES = {
    'zh-CN': dict(final='成片', row='分镜 {n} · {t0:.1f}–{t1:.1f} 秒', text='分镜 {n} 图片提示词', image='分镜 {n} 分镜图',
                  hop='第 {n} 跳视频', sheet_text='角色设定图提示词', sheet_image='角色设定图', note='按下方分镜行逐跳生成整条长视频：每一行的视频提示词和连到它的分镜图决定那一跳。'),
    'en-US': dict(final='Final video', row='Shot {n} · {t0:.1f}–{t1:.1f} s', text='Shot {n} image prompt',
                  image='Shot {n} storyboard image', hop='Hop {n} video', sheet_text='Character sheet prompt',
                  sheet_image='Character sheet',
                  note='Generates the whole video from the rows below, one hop per row: each row\'s video prompt and the images connected to it.'),
}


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


def board_operations(snapshot, payload, command_id, text_assets):
    """The atomic canvas operations that lay out a new board."""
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
    header_width = final_card[0] + (GAP + TEXT_CARD[0] + GAP + sheet_card[0] if payload.characterPrompt else 0)
    operations = [
        dict(type='canvas.show', payload=dict(positionSpace='canvas', item=dict(
            id=board_id, projectId=project_id, kind='group', title=payload.title, position=_board_position(snapshot, payload),
            width=PAD + max(row_size[0], header_width) + PAD, height=first_row + len(payload.rows) * (row_size[1] + GAP) + PAD,
            longVideo=dict(role='board')))),
        dict(type='canvas.createGeneration', payload=dict(
            spec=dict(id=final_spec, projectId=project_id, kind='video', purpose='generation', modelConfigId=payload.videoModelConfigId,
                      prompt=text['note'], parameters={**video_parameters, 'durationSeconds': board_seconds(len(payload.rows), has_video)}),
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
        names = {key: value.format(n=hop + 1, t0=start, t1=start + seconds) for key, value in text.items() if key != 'note'}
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


def create_board(projects, command, *, session=None, source='ui'):
    """Write each row's image prompt as a text asset, then lay out the board in one commit."""
    from opendirector.application.creation_assets import CreationAssets
    from opendirector.application.creation_canvas import CreationCanvas
    replay = projects.replay(command)
    if replay is not None:
        return replay
    payload = command.payload
    texts = {hop: (f'shot_{hop + 1:02d}_image_prompt.txt', row.imagePrompt) for hop, row in enumerate(payload.rows) if row.imagePrompt}
    if payload.characterPrompt:
        texts['sheet'] = ('character_sheet_prompt.txt', payload.characterPrompt)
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
                                   payload=dict(operations=board_operations(before, payload, command.commandId, assets))))
        return CreationCanvas(projects).apply(before, batch)

    return projects.commit(command, accept, session=session, source=source)
