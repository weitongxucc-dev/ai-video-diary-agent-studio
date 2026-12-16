"""Settle only a fully delimited, single-cue text replacement proven by its saved versions."""
import json
import re


# Recognize a complete request, never guess where unquoted text stops and
# another action starts. The literal may itself contain a command.
_REPLACEMENT = re.compile(
    r'(?:请|帮我)?再?(?:把|将)?(?P<target>当前字幕|这句字幕|字幕|刚才那句|这句)'
    r'(?:改为|改成|换成)[ ：:]*'
    r'(?P<literal>“[^“”\r\n]+”|「[^「」\r\n]+」|"[^"\r\n]+")[。！!]?'
)


def completed_subtitle_text_edit(connection, turn_id, locator):
    if locator.get('phase') != 'apply' or locator.get('status') != 'recorded':
        return None
    turns = connection.execute('SELECT t.*, r.workspace_id,r.member_id,r.scope_kind,r.scope_id,r.request_context_json '
        'FROM assistant_conversation_turns t JOIN assistant_conversations c ON c.id=t.conversation_id '
        'JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.conversation_id=c.id '
        'AND r.workspace_id=c.workspace_id AND r.member_id=c.member_id AND r.scope_kind=c.scope_kind AND r.scope_id=c.scope_id '
        "WHERE t.id=? AND r.outcome='consumed' LIMIT 2", (turn_id,)).fetchall()
    if len(turns) != 1:
        return None
    turn = turns[0]
    events = json.loads(turn['events_json'])
    if any(event.get('type') == 'assistant_input' for event in events):
        return None
    context = json.loads(turn['request_context_json'])
    workspace, task, member = turn['workspace_id'], turn['scope_id'], turn['member_id']
    if (turn['scope_kind'], context.get('kind'), context.get('task_id'), locator.get('task_id')) != ('task', 'task', task, task):
        return None
    snapshot = context.get('target_snapshot') or {}
    if (context.get('source_kind') or context.get('source_input_id') or context.get('source_input_turn_id')
            or context.get('selected_reference') or context.get('selected_object_refs') or snapshot.get('selected_references')):
        return None

    instruction = turn['user_message'].strip()
    match = _REPLACEMENT.fullmatch(instruction)
    if not match:
        return None
    text = match['literal'][1:-1]

    claims = connection.execute("SELECT id,payload_json FROM task_events WHERE workspace_id=? AND task_id=? "
        "AND event_type='edit_request_claimed' AND json_extract(payload_json,'$.inputs.assistant_turn_id')=? LIMIT 2",
        (workspace, task, turn_id)).fetchall()
    if len(claims) != 1:
        return None
    claim = json.loads(claims[0]['payload_json'])
    request_id = str(locator.get('request_id'))
    if (claim.get('member_id'), claim.get('request_id'), claim.get('phase'), claim.get('input_digest')) != (
            member, request_id, 'apply', locator.get('input_digest')):
        return None
    inputs = claim['inputs']
    track_id, cue_id = inputs.get('track_id'), inputs.get('cue_id')
    base_id, sequence = inputs.get('expected_timeline_version_id'), inputs.get('expected_timeline_sequence')
    if (set(inputs) - {'assistant_turn_id', 'request_id', 'operation_type', 'text', 'cue_id', 'track_id',
                       'expected_timeline_version_id', 'expected_timeline_sequence'}
            or (inputs.get('request_id'), inputs.get('operation_type'), inputs.get('text')) != (request_id, 'UpdateSubtitleCue', text)
            or not cue_id or not base_id or not isinstance(sequence, int)
            or (base_id, sequence) != (snapshot.get('timeline_version_id'), snapshot.get('timeline_sequence'))):
        return None
    saved = connection.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND task_id=? AND id=? "
        "AND event_type='edit_request_result'", (workspace, task, claims[0]['id'] + '_result')).fetchone()
    result = json.loads(saved['payload_json']) if saved else {}
    receipt_operation = (result.get('response') or {}).get('operation') or {}
    if result.get('status_code') != 200 or receipt_operation != locator['result']['operation']:
        return None
    operation = connection.execute("SELECT o.*, i.constraints_json FROM edit_operations o "
        "JOIN edit_proposals p ON p.id=o.proposal_id AND p.workspace_id=o.workspace_id AND p.task_id=o.task_id "
        "JOIN edit_intents i ON i.id=p.intent_id AND i.workspace_id=o.workspace_id AND i.task_id=o.task_id "
        "WHERE o.workspace_id=? AND o.task_id=? AND o.id=? AND o.operation_type='UpdateSubtitleCue' AND o.status='applied'",
        (workspace, task, receipt_operation.get('id'))).fetchone()
    if operation is None:
        return None
    result_id, operation_id = operation['result_version_id'], operation['id']
    origin = json.loads(operation['constraints_json']).get('request_source') or {}
    action = {key: inputs[key] for key in ('operation_type', 'cue_id', 'track_id', 'text') if key in inputs}
    if ((origin.get('workspace_id'), origin.get('task_id'), origin.get('member_id'), origin.get('conversation_id'),
            origin.get('assistant_turn_id'), origin.get('request_id'), origin.get('raw_command'), origin.get('action'),
            origin.get('expected_timeline_version_id'), origin.get('expected_timeline_sequence')) != (
                workspace, task, member, turn['conversation_id'], turn_id, request_id, instruction, action, base_id, sequence)
            or origin.get('input_id') or origin.get('input_turn_id')
            or (operation['base_version_id'], receipt_operation.get('result_version_id')) != (base_id, result_id)):
        return None
    task_row = connection.execute('SELECT payload FROM creation_tasks WHERE workspace_id=? AND id=?', (workspace, task)).fetchone()
    if task_row is None or json.loads(task_row['payload']).get('current_timeline_version_id') != result_id:
        return None
    versions = connection.execute('SELECT * FROM timeline_versions WHERE workspace_id=? AND task_id=? '
        'AND id IN (?,?) AND candidate_id IS NULL ORDER BY sequence', (workspace, task, base_id, result_id)).fetchall()
    if len(versions) != 2:
        return None
    base, after = versions
    if ((base['id'], base['sequence'], after['id'], after['parent_version_id'], after['sequence'], after['created_by_operation_id'])
            != (base_id, sequence, result_id, base_id, sequence + 1, operation_id)):
        return None

    payload = json.loads(operation['payload_json'])
    before_text, saved_track_id = payload.get('expected_text'), payload.get('track_id')
    if ((payload.get('base_version_id'), payload.get('cue_id'), payload.get('text')) != (base_id, cue_id, text)
            or (track_id is not None and track_id != saved_track_id) or not before_text or before_text == text
            or not single_subtitle_text_delta(connection, base, after, saved_track_id, cue_id, before_text, text)):
        return None
    if match['target'] in ('刚才那句', '这句') and not follows_saved_subtitle(connection, turn, task, base, cue_id, before_text):
        return None
    return {'scope': 'single_subtitle_text_edit', 'task_id': task, 'request_id': request_id, 'operation_id': operation_id,
        'target_id': cue_id, 'base_version_id': base_id, 'result_version_id': result_id,
        'text_after': text, 'summary': '字幕已保存，可以撤销。成片尚未更新。'}


def follows_saved_subtitle(connection, turn, task, base, cue_id, before_text):
    previous = connection.execute("SELECT result_json FROM assistant_conversation_turns WHERE conversation_id=? "
        "AND sequence<? AND user_message<>'' ORDER BY sequence DESC LIMIT 1", (turn['conversation_id'], turn['sequence'])).fetchone()
    saved = (json.loads(previous['result_json'] or '{}').get('completed_local_edit') or {}) if previous else {}
    return (saved.get('scope'), saved.get('task_id'), saved.get('operation_id'), saved.get('result_version_id'),
            saved.get('target_id'), saved.get('text_after')) == (
                'single_subtitle_text_edit', task, base['created_by_operation_id'], base['id'], cue_id, before_text)


def single_subtitle_text_delta(connection, base, result, track_id, cue_id, before_text, text):
    snapshots = [json.loads(version['snapshot_json']) for version in (base, result)]
    tracks = connection.execute('SELECT id,timeline_version_id,payload_json FROM subtitle_tracks '
        'WHERE workspace_id=? AND task_id=? AND timeline_version_id IN (?,?)',
        (base['workspace_id'], base['task_id'], base['id'], result['id'])).fetchall()
    if len(tracks) != 2 or len({track['timeline_version_id'] for track in tracks}) != 2:
        return False
    tracks_by_version = {track['timeline_version_id']: track for track in tracks}
    before_track, after_track = [tracks_by_version[version['id']] for version in (base, result)]
    if before_track['id'] != track_id:
        return False
    for index, track in enumerate((before_track, after_track)):
        if snapshots[index].pop('subtitle_track_ids', None) != [track['id']]:
            return False

    def only_text_changed(before, after):
        old_cues, new_cues = before.get('cues', []), after.get('cues', [])
        if len(old_cues) != 1 or len(new_cues) != 1:
            return False
        cue = old_cues[0]
        return ((cue.get('id'), cue.get('text')) == (cue_id, before_text)
                and {**before, 'cues': [{**cue, 'text': text}]} == after)

    def omit(mapping, keys):
        return {key: value for key, value in mapping.items() if key not in keys}

    track_metadata = {'id', 'timeline_version_id', 'artifact_ref', 'transform_id', 'created_at', 'updated_at'}
    subtitle_tracks = [omit(json.loads(track['payload_json']), track_metadata) for track in (before_track, after_track)]
    montage = [omit(item.pop('montage', {}), {'updated_at', 'message'}) for item in snapshots]
    # Saving a subtitle invalidates previous output. Prove that the references
    # removed are exactly those from the base, with no replacement delivery.
    before, saved = montage
    outputs = [before[key] for key in ('output_path', 'subtitle_path') if before.get(key)]
    if snapshots[1].get('invalidated_refs') != outputs or snapshots[1].get('edit_operation_id') != result['created_by_operation_id']:
        return False
    if outputs:
        if before.get('status') != 'rendered' or before.get('low_confidence_clip_count') != 0:
            return False
        before.update(output_path=None, subtitle_path=None, status='ready')
    if saved.get('output_path') or saved.get('subtitle_path'):
        return False
    covers = [item.pop('cover_asset_id', None) for item in snapshots]
    if any(covers):
        # A carried cover receives a fresh ID. Its source, frame, layout,
        # artifact and transform must all remain identical.
        if not all(covers):
            return False
        payloads = []
        for version, cover_id in zip((base, result), covers, strict=True):
            row = connection.execute(
                'SELECT payload_json FROM cover_assets WHERE workspace_id=? AND task_id=? AND timeline_version_id=? AND id=?',
                (version['workspace_id'], version['task_id'], version['id'], cover_id)).fetchone()
            if row is None:
                return False
            cover = json.loads(row['payload_json'])
            if (cover.get('id'), cover.get('timeline_version_id')) != (cover_id, version['id']):
                return False
            payloads.append(omit(cover, {'id', 'timeline_version_id', 'created_at', 'updated_at'}))
        if payloads[0] != payloads[1]:
            return False
    snapshot_metadata = {'edit_operation_id', 'invalidated_refs'}
    return (omit(snapshots[0], snapshot_metadata) == omit(snapshots[1], snapshot_metadata)
            and only_text_changed(*subtitle_tracks) and only_text_changed(*montage))
