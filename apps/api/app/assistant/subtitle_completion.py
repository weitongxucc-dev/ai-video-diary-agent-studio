"""Verify bounded subtitle edits against the original request and both saved versions."""
import json
import re

from app.assistant.edit_evidence import stage_changes_match, unchanged_cover
from app.creation.editing.command_compile import ORDINAL_NUMBER, edit_index
from app.subtitle_style import compile_subtitle_style_command, style_matches


# Recognize a complete request, never guess where unquoted text stops and
# another action starts. The literal may itself contain a command.
SUBTITLE_REPLACEMENT = re.compile(
    r'(?:请|帮我)?再?(?:把|将)?(?:当前作品)?(?P<position>顶部|底部)?'
    rf'(?:第\s*(?P<number>{ORDINAL_NUMBER})\s*(?:条|句)\s*)?'
    r'(?P<target>(?:当前|这句|这条|那条)?(?:新增)?(?P<language>中文|英文)?字幕|刚才那句|这句)(?:的?文字)?'
    r'(?:改为|改成|换成|改回)[ ：:]*'
    r'(?P<literal>“[^“”\r\n]+”|「[^「」\r\n]+」|"[^"\r\n]+")'
    r'(?:(?:并)?(?:直接)?保存(?:到(?:当前)?草稿)?)?(?P<limits>[。！!，,；;].*)?'
)


def subtitle_index(match, count):
    """Only a unique cue or an explicit one-based row can be addressed without guessing."""
    if not match['number']:
        return 0 if count == 1 else None
    index = edit_index(match['number'])
    return index if index is not None and 0 <= index < count and match['target'].endswith('字幕') else None


def matches_saved_scope(match, track, montage):
    """Only settle preservation clauses we can verify, never a subsequent action."""
    positions = {'顶部': 'top', '底部': 'bottom'}
    position = track['style'].get('position')
    if match['position'] and positions[match['position']] != position:
        return False
    if match['language'] and track['language'] != {'中文': 'zh-CN', '英文': 'en-US'}[match['language']]:
        return False
    index = subtitle_index(match, len(track['cues']))
    if index is None:
        return False
    cue = track['cues'][index]
    for clause in re.split(r'[。！!，,；;]', match['limits'] or ''):
        clause = clause.strip()
        if not clause or re.fullmatch(r'只改(?:这条|这句)?字幕的?文字|其他不变|(?:直接)?保存(?:到(?:当前)?草稿)?', clause):
            continue
        if all(re.fullmatch(r'不要?(?:重新)?(?:制作|预览|发布|出片|读取(?:原片(?:或音频)?|音频))', part.strip())
               for part in clause.split('、')):
            continue
        if not clause.startswith('保留'):
            return False
        for item in re.split('[、和]', clause.removeprefix('保留')):
            item = item.strip()
            if item in ('顶部位置', '底部位置') and positions[item[:2]] == position:
                continue
            interval = re.fullmatch(r'(\d+(?:\.\d+)?)\s*(?:至|到|–|-)\s*(\d+(?:\.\d+)?)\s*秒时段', item)
            if interval and (float(interval[1]), float(interval[2])) == (cue['start_seconds'], cue['end_seconds']):
                continue
            clips = re.fullmatch(r'(\d+)\s*个镜头', item)
            if clips and clips[1] == str(len(montage['clips'])):
                continue
            if item == '原声' and any(t['role'] == 'original' and not t['muted'] and t['clips']
                                     for t in (montage.get('audio_timeline') or {}).get('tracks', [])):
                continue
            return False
    return True


def standalone_subtitle_context(message, facts, version):
    """Select a smaller model view, never authorize or execute an edit."""
    match = SUBTITLE_REPLACEMENT.fullmatch(message.strip())
    if not match or match['target'] in ('刚才那句', '这句') or not version:
        return False
    tracks = facts.get('subtitle_tracks', [])
    if (facts.get('selected_refs') or facts.get('subtitle_track_count') != 1 or len(tracks) != 1
            or facts.get('subtitle_tracks_truncated') or facts.get('audio_tracks_truncated')
            or facts.get('clips_truncated') or not facts.get('current_timeline_version_id')):
        return False
    track = tracks[0]
    current = facts['current_timeline_version_id'], facts.get('timeline_sequence')
    capabilities = facts.get('_edit_capabilities') or {}
    if (current != (version.get('timeline_version_id'), version.get('timeline_sequence'))
            or current != (capabilities.get('timeline_version_id'), capabilities.get('timeline_sequence'))
            or capabilities.get('task_id') != facts.get('task_id')
            or track.get('timeline_version_id') != current[0] or track.get('status') != 'valid'
            or track.get('cue_count') != 1 or track.get('cues_truncated') or len(track.get('cues', [])) != 1
            or track['cues'][0].get('text_truncated') or track['cues'][0].get('text') == match['literal'][1:-1]):
        return False
    direct = capabilities.get('direct_apply') or {}
    return (any(op.get('operation_type') == 'UpdateSubtitleCue' and op.get('available') is True
                for op in direct.get('operations', []))
            and matches_saved_scope(match, track, {'clips': facts['clips'],
                                                    'audio_timeline': {'tracks': facts['audio_tracks']}}))


def completed_subtitle_edit(connection, change):
    turn, action, operation = change.turn, change.action, change.operation
    base, after = change.base, change.after
    base_id, task = base['id'], base['task_id']
    instruction = turn['user_message'].strip()
    track_id, cue_id = action.get('track_id'), action.get('cue_id')
    match = SUBTITLE_REPLACEMENT.fullmatch(instruction)
    try:
        patch = compile_subtitle_style_command(instruction, single_track_edit=True)
    except ValueError:
        # Historical or model-driven turns can contain invalid parameters.
        return None
    if not match and not patch:
        return None
    operation_type = 'ConfigureSubtitleTrack' if patch else 'UpdateSubtitleCue'

    if operation['operation_type'] != operation_type:
        return None
    if patch:
        if action != {'operation_type': operation_type, 'style': patch}:
            return None
    else:
        text = match['literal'][1:-1]
        if (not cue_id or set(action) - {'operation_type', 'text', 'cue_id', 'track_id'}
                or action.get('operation_type') != operation_type or action.get('text') != text):
            return None
    payload = json.loads(operation['payload_json'])
    if patch:
        if (payload != {'base_version_id': base_id, 'style': patch}
                or not subtitle_delta(connection, base, after, style_patch=patch)):
            return None
        if position := patch.get('position'):
            label = {'top': '顶部', 'middle': '中间', 'bottom': '底部'}[position]
            return {**change.identity, 'scope': 'subtitle_position', 'position': position,
                    'summary': f'字幕已移到画面{label}，可以撤销。成片尚未更新。'}
        field, value = next(iter(patch.items()))
        label = {'font_size':'字号', 'stroke_width':'描边宽度', 'background_opacity':'背景不透明度',
                 'primary_color':'文字颜色', 'stroke_color':'描边颜色', 'background_color':'背景颜色',
                 'emphasis_color':'强调颜色'}[field]
        shown = f'{value * 100:g}%' if field == 'background_opacity' else value
        return {**change.identity, 'scope': 'subtitle_style', 'style': patch,
                'summary': f'字幕{label}已设为 {shown}，可以撤销。成片尚未更新。'}
    before_text, saved_track_id = payload.get('expected_text'), payload.get('track_id')
    if ((payload.get('base_version_id'), payload.get('cue_id'), payload.get('text')) != (base_id, cue_id, text)
            or (track_id is not None and track_id != saved_track_id) or not before_text or before_text == text
            or not subtitle_delta(connection, base, after, track_id=saved_track_id, cue_id=cue_id,
                                  before_text=before_text, text=text, match=match)):
        return None
    if match['target'] in ('刚才那句', '这句') and not follows_saved_subtitle(connection, turn, task, base, cue_id, before_text):
        return None
    return {**change.identity, 'scope': 'single_subtitle_text_edit', 'target_id': cue_id,
        'text_after': text, 'summary': '字幕已保存，可以撤销。成片尚未更新。'}


def follows_saved_subtitle(connection, turn, task, base, cue_id, before_text):
    previous = connection.execute("SELECT result_json FROM assistant_conversation_turns WHERE conversation_id=? "
        "AND sequence<? AND user_message<>'' ORDER BY sequence DESC LIMIT 1", (turn['conversation_id'], turn['sequence'])).fetchone()
    saved = (json.loads(previous['result_json'] or '{}').get('completed_local_edit') or {}) if previous else {}
    return (saved.get('scope'), saved.get('task_id'), saved.get('operation_id'), saved.get('result_version_id'),
            saved.get('target_id'), saved.get('text_after')) == (
                'single_subtitle_text_edit', task, base['created_by_operation_id'], base['id'], cue_id, before_text)


def subtitle_delta(connection, base, result, *, style_patch=None, track_id=None, cue_id=None,
                   before_text=None, text=None, match=None):
    snapshots = [json.loads(version['snapshot_json']) for version in (base, result)]
    tracks = connection.execute('SELECT id,timeline_version_id,payload_json FROM subtitle_tracks '
        'WHERE workspace_id=? AND task_id=? AND timeline_version_id IN (?,?)',
        (base['workspace_id'], base['task_id'], base['id'], result['id'])).fetchall()
    if len(tracks) != 2 or len({track['timeline_version_id'] for track in tracks}) != 2:
        return False
    tracks_by_version = {track['timeline_version_id']: track for track in tracks}
    before_track, after_track = [tracks_by_version[version['id']] for version in (base, result)]
    if not style_patch and before_track['id'] != track_id:
        return False
    for index, track in enumerate((before_track, after_track)):
        if snapshots[index].pop('subtitle_track_ids', None) != [track['id']]:
            return False

    def only_text_changed(before, after):
        old_cues, new_cues = before.get('cues', []), after.get('cues', [])
        index = subtitle_index(match, len(old_cues))
        if index is None or len(new_cues) != len(old_cues):
            return False
        cue = old_cues[index]
        expected = list(old_cues)
        expected[index] = {**cue, 'text': text}
        return ((cue.get('id'), cue.get('text')) == (cue_id, before_text)
                and {**before, 'cues': expected} == after)

    def omit(mapping, keys):
        return {key: value for key, value in mapping.items() if key not in keys}

    track_metadata = {'id', 'timeline_version_id', 'artifact_ref', 'transform_id', 'created_at', 'updated_at'}
    subtitle_tracks = [json.loads(track['payload_json']) for track in (before_track, after_track)]
    if not stage_changes_match(*snapshots, subtitle_tracks[:1], subtitle_tracks[1:], result['created_by_operation_id']):
        return False
    subtitle_tracks = [omit(track, track_metadata) for track in subtitle_tracks]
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
    if not unchanged_cover(connection, base, result, snapshots):
        return False
    snapshot_metadata = {'stage_segment_invalidations', 'edit_operation_id', 'invalidated_refs', 'cover_asset_id'}
    if omit(snapshots[0], snapshot_metadata) != omit(snapshots[1], snapshot_metadata):
        return False
    if style_patch:
        old, new = subtitle_tracks
        style = old['style']
        return (before == saved and old.get('status') == 'valid' and bool(old['cues'])
                and style.get('enabled', True) and not style_matches(style, style_patch)
                and {**old, 'style': {**style, **style_patch}} == new)
    # Original footage can carry a separate subtitle track without narration
    # cues. In that case the entire normalized montage must remain identical.
    track_only = before.get('script_id') is None and before.get('cues') == [] and before == saved
    return (only_text_changed(*subtitle_tracks) and (track_only or only_text_changed(*montage))
            and matches_saved_scope(match, subtitle_tracks[1], saved))
