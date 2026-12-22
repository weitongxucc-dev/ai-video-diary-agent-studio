"""Bind an assistant edit to one request, its recorded operation and adjacent versions."""
from dataclasses import dataclass
from datetime import datetime
from uuid import NAMESPACE_URL, uuid5
import json
from sqlite3 import Row

from app.creation.editing.fixed_edit_policy import fixed_edit_rule


def local_request_id(turn_id):
    return uuid5(NAMESPACE_URL, f'yaohe:local-edit:{turn_id}')


def has_local_edit_scope(context):
    return not (any(context.get(key) for key in ('source_kind', 'source_input_id', 'source_input_turn_id',
                'selected_reference', 'selected_object_refs', 'profile_reference', 'knowledge_reference',
                'protect_manual_timeline_draft')) or (context.get('target_snapshot') or {}).get('selected_references'))


@dataclass(frozen=True)
class VerifiedChange:
    turn: Row
    context: dict
    action: dict
    operation: Row
    base: Row
    after: Row
    request_id: str

    @property
    def identity(self):
        return {'task_id': self.base['task_id'], 'request_id': self.request_id,
                'operation_id': self.operation['id'], 'base_version_id': self.base['id'],
                'result_version_id': self.after['id']}


def verified_change(connection, turn_id, locator):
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
    if not has_local_edit_scope(context):
        return None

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
    operation_type = inputs.get('operation_type')
    base_id, sequence = inputs.get('expected_timeline_version_id'), inputs.get('expected_timeline_sequence')
    metadata = {'assistant_turn_id', 'request_id', 'expected_timeline_version_id', 'expected_timeline_sequence'}
    action = {key: value for key, value in inputs.items() if key not in metadata}
    if (inputs.get('request_id') != request_id or inputs.get('assistant_turn_id') != turn_id
            or not base_id or not isinstance(sequence, int) or fixed_edit_rule(action) is None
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
        "WHERE o.workspace_id=? AND o.task_id=? AND o.id=? AND o.operation_type=? AND o.status='applied'",
        (workspace, task, receipt_operation.get('id'), operation_type)).fetchone()
    if operation is None:
        return None
    result_id, operation_id = operation['result_version_id'], operation['id']
    origin = json.loads(operation['constraints_json']).get('request_source') or {}
    recorded_action = dict(action)
    if 'expected_replacement_asset_updated_at' in recorded_action:
        revision = recorded_action.pop('expected_replacement_asset_updated_at')
        try:
            if datetime.fromisoformat(revision) != datetime.fromisoformat(origin['expected_replacement_asset_updated_at']):
                return None
        except (KeyError, TypeError, ValueError):
            return None
    if ((origin.get('workspace_id'), origin.get('task_id'), origin.get('member_id'), origin.get('conversation_id'),
            origin.get('assistant_turn_id'), origin.get('request_id'), origin.get('raw_command'), origin.get('action'),
            origin.get('expected_timeline_version_id'), origin.get('expected_timeline_sequence')) != (
                workspace, task, member, turn['conversation_id'], turn_id, request_id, turn['user_message'].strip(), recorded_action, base_id, sequence)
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

    if fixed_edit_rule(action).journal == 'bound':
        # A tool call alone cannot settle a compound instruction. Only the
        # local executor creates this request, and the full text is rebound below.
        if (request_id != str(local_request_id(turn_id))
                or receipt_operation.get('payload') != json.loads(operation['payload_json'])):
            return None
        projection = result['response'].get('montage')
        snapshot = json.loads(after['snapshot_json'])
        montage = snapshot.get('montage')
        if not projection or not montage or snapshot.get('edit_operation_id') != operation_id:
            return None
        if any(projection[key] != montage[key] for key in ('id', 'task_id', 'duration_seconds', 'status')):
            return None
        # Compare the approved clip data, not just IDs and timeline positions.
        # The public projection calls source_path source_reference.
        from app.schemas import CreationTaskMontageClipResponse
        clips = [CreationTaskMontageClipResponse.model_validate(
            {**clip, 'source_reference': clip['source_path']}).model_dump(mode='json')
            for clip in montage['clips']]
        if clips != projection['clips']:
            return None
        if any(projection[key] != montage[key] for key in ('video_tracks', 'graphic_overlays') if key in montage):
            return None
    return VerifiedChange(turn, context, action, operation, base, after, request_id)


def _tracks(connection, version, ids):
    rows = connection.execute('SELECT id, payload_json FROM subtitle_tracks '
        'WHERE workspace_id=? AND task_id=? AND timeline_version_id=?',
        (version['workspace_id'], version['task_id'], version['id'])).fetchall()
    by_id = {row['id']: json.loads(row['payload_json']) for row in rows}
    if sorted(by_id) != sorted(ids):
        return None
    return [by_id[key] for key in ids]


def _decode_tracks(rows):
    from app.creation.contracts import SubtitleCue, SubtitleTrack
    return [SubtitleTrack(**{**row, 'cues': [SubtitleCue(**item) for item in row['cues']]}) for row in rows]


def stage_changes_match(old, new, tracks, changed, operation_id):
    from app.creation.transactions import stage_invalidations_for_edit

    if not old.get('stage_segments'):
        return old.get('stage_segment_invalidations') == new.get('stage_segment_invalidations')
    expected = stage_invalidations_for_edit(old, new.get('montage'), _decode_tracks(tracks), _decode_tracks(changed), operation_id)
    return expected == new.get('stage_segment_invalidations', {})


def content(data, derived):
    return {key: value for key, value in data.items() if key not in derived}


def unchanged_cover(connection, base, result, snapshots):
    covers = [item.get('cover_asset_id') for item in snapshots]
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
            payloads.append(content(cover, {'id', 'timeline_version_id', 'created_at', 'updated_at'}))
        if payloads[0] != payloads[1]:
            return False
    return True


def completed_fixed_edit(connection, change):
    """Recompile the original input and compare the entire edited montage and subtitle tracks."""
    from types import SimpleNamespace
    from app.creation.editing.command_compile import CommandParseRejected
    from app.creation.editing.fixed_command import compile_fixed_command
    from app.creation.editing.picture import EditConflict

    rule = fixed_edit_rule(change.action)
    if rule is None or rule.journal == 'subtitle':
        return None
    base, after = change.base, change.after
    old, new = (json.loads(v['snapshot_json']) for v in (base, after))
    before, saved = old.get('montage'), new.get('montage')
    if not before or not saved or new.get('edit_operation_id') != change.operation['id']:
        return None
    tracks = _tracks(connection, base, old.get('subtitle_track_ids', []))
    changed = _tracks(connection, after, new.get('subtitle_track_ids', []))
    if tracks is None or changed is None:
        return None
    if rule.journal == 'bound':
        return _completed_bound_edit(change, old, new, tracks, changed)
    if len(tracks) != len(changed):
        return None
    try:
        plan = compile_fixed_command(change.context.get('stage'), change.turn['user_message'].strip(),
                                     before, lambda: [SimpleNamespace(**t) for t in tracks])
    except (EditConflict, CommandParseRejected):
        return None
    if not plan or plan.unchanged or plan.request.action_values() != change.action:
        return None
    payload = json.loads(change.operation['payload_json'])
    if rule.journal == 'audio':
        edit = payload.get('edit') or {}
        if (edit.get('base_version_id') != base['id'] or payload.get('audio_timeline') != saved.get('audio_timeline')
                or any(edit.get(k) != v for k, v in change.action['audio_edit'].items())):
            return None
    elif any(payload.get(k) != value for k, value in change.action.items() if k != 'operation_type'):
        return None

    outputs = [before[k] for k in ('output_path', 'subtitle_path') if before.get(k)]
    if rule.clears_cover:
        if new.get('cover_asset_id'):
            return None
        if old.get('cover_asset_id'):
            cover = connection.execute('SELECT payload_json FROM cover_assets WHERE workspace_id=? AND task_id=? '
                'AND timeline_version_id=? AND id=?', (base['workspace_id'], base['task_id'], base['id'],
                old['cover_asset_id'])).fetchone()
            if cover is None:
                return None
            artifact = json.loads(cover['payload_json']).get('artifact_ref')
            if artifact:
                outputs.append(artifact)
    elif not unchanged_cover(connection, base, after, (old, new)):
        return None
    if not stage_changes_match(old, new, tracks, changed, change.operation['id']):
        return None
    derived_snapshot = {'stage_segment_invalidations', 'montage', 'subtitle_track_ids', 'edit_operation_id', 'cover_asset_id', 'invalidated_refs'}
    if new.get('invalidated_refs') != outputs or content(old, derived_snapshot) != content(new, derived_snapshot):
        return None
    pending = sum(c['needs_confirmation'] for c in plan.expected['clips'])
    expected = dict(plan.expected, low_confidence_clip_count=pending, status='waiting_for_user' if pending else 'ready',
                    output_path=None, subtitle_path=None)
    if content(expected, {'message', 'updated_at'}) != content(saved, {'message', 'updated_at'}):
        return None
    derived = {'id', 'timeline_version_id', 'artifact_ref', 'transform_id', 'created_at', 'updated_at'}
    for track, current in zip(tracks, changed, strict=True):
        if plan.visibility is not None:
            track['style']['enabled'] = plan.visibility[track['id']]
        if content(track, derived) != content(current, derived):
            return None
    return {**change.identity, 'scope': 'exact_edit', 'action': change.action,
            'summary': f'{plan.description}。修改已保存，可以撤销。成片尚未更新。'}


def _completed_bound_edit(change, old, new, tracks, changed):
    from types import SimpleNamespace
    from app.creation.editing.bound_commands import bind_command
    from app.creation.editing.picture import EditConflict

    version = SimpleNamespace(id=change.base['id'], snapshot=old)
    try:
        command = bind_command(change.turn['user_message'], version, lambda: _decode_tracks(tracks),
                               recorded_revision=change.action.get('expected_replacement_asset_updated_at'))
    except (EditConflict, ValueError, KeyError):
        return None
    if not command or command.confirm or command.unchanged or command.action != change.action:
        return None
    action = command.action
    before, saved = old['montage'], new['montage']
    if not stage_changes_match(old, new, tracks, changed, change.operation['id']):
        return None
    if saved.get('output_path') or saved.get('subtitle_path'):
        return None
    if any(t.get('timeline_version_id') != change.after['id'] for t in changed):
        return None
    if action['operation_type'] in ('EditVideoTrack', 'AdjustVisualEffects'):
        from app.creation.editing.timeline_bindings import timeline_satisfied
        if not timeline_satisfied(action, saved):
            return None
        if action['operation_type'] == 'AdjustVisualEffects':
            if ([c['id'] for c in before['clips']] != [c['id'] for c in saved['clips']]
                    or any(c != d for c, d in zip(before['clips'], saved['clips'])
                           if c['id'] not in action['clip_ids'])):
                return None
        elif before['clips'] != saved['clips']:
            return None
    if 'track_id' in action or action['operation_type'] == 'AddFirstSubtitleCue':
        if before['clips'] != saved['clips'] or before.get('audio_timeline') != saved.get('audio_timeline'):
            return None
        def lines(items):
            return [(c['text'], c['start_seconds'], c['end_seconds']) for c in items]
        if 'track_id' in action:
            edit = command.subtitles
            expected = sorted((t.language, [(c.text, c.start_seconds, c.end_seconds) for c in t.cues])
                              for t in edit.changed_tracks + edit.retained_tracks if t.cues)
        else:
            expected = [(action['language'], lines([action]))]
        if sorted((t['language'], lines(t['cues'])) for t in changed) != expected:
            return None
        summary = '字幕已保存，可以撤销。成片尚未更新。'
    else:
        keys = ('clips', 'duration_seconds', 'video_tracks', 'graphic_overlays', 'audio_timeline')
        if all(before.get(k) == saved.get(k) for k in keys):
            return None
        summary = '剪辑已保存，可以撤销。成片尚未更新。'
    return {**change.identity, 'scope': 'exact_edit', 'action': action, 'summary': summary}
