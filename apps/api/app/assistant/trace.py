from __future__ import annotations

from app.assistant.model_usage import public_attempts

import hashlib
import math
import re
from datetime import datetime, timezone
from typing import Literal, TypedDict


REVIEWER_KINDS = ('evidence_scout', 'script_reviewer', 'visual_reviewer', 'audio_reviewer')
RUNTIME_RECEIPT_FIELDS = ('session_id', 'provider', 'model', 'provider_usage', 'usage_status', 'usage_details',
                          'trace_events', 'agent_run_id', 'context_source_entry_id', 'context_source_connection')
MODEL_ATTEMPT_EVIDENCE_MISSING = '_model_attempt_evidence_missing'
_RUNTIME_EVENT_TYPES = {
    'agent_start', 'agent_end', 'agent_settled', 'turn_start', 'turn_end',
    'tool_start', 'tool_progress', 'tool_end', 'nested_tool', 'compaction_start', 'compaction_end', 'retry',
    'model_start', 'model_end',
}
_RUNTIME_EVENT_IDENTIFIERS = ('event_id', 'parent_event_id', 'tool_call_id', 'tool_name', 'status', 'failure_class')
_REFERENCE_KINDS = {
    'conversation_id': 'conversation', 'turn_id': 'turn', 'tool_call_id': 'tool_call',
    'request_id': 'business_request', 'failed_request_id': 'business_request',
    'job_id': 'job', 'execution_job_id': 'job', 'output_id': 'output',
    'output_reference': 'output', 'artifact_id': 'output', 'operation_id': 'operation',
    'task_id': 'task', 'input_id': 'input', 'input_turn_id': 'turn',
    'assistant_turn_id': 'turn',
    'timeline_version_id': 'timeline', 'base_version_id': 'timeline',
    'result_version_id': 'timeline', 'artifact_ref': 'output',
    'output_ref': 'output', 'observation_id': 'output',
}


def _is_logical_reference(key: str, value: object) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 256:
        return False
    if re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.:-]*', value):
        return True
    if _REFERENCE_KINDS[key] != 'output':
        return False
    # Registered artifact records use relative artifacts/ names; the
    # narration repository publishes its own logical scheme.
    if re.fullmatch(r'narration://artifact/[A-Za-z0-9_-]{1,128}', value):
        return True
    return re.fullmatch(r'artifacts/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*', value) is not None


def safe_runtime_trace_events(events: object) -> list[dict]:
    if not isinstance(events, list):
        return []
    safe = []
    for event in events[:1000]:
        if (not isinstance(event, dict) or not isinstance(event.get('type'), str)
                or event['type'] not in _RUNTIME_EVENT_TYPES):
            continue
        item = {'type': event['type']}
        for key in ('step', 'at_ms', 'duration_ms'):
            if type(value := event.get(key)) is int and 0 <= value <= 253402300799999:
                item[key] = value
        for key in _RUNTIME_EVENT_IDENTIFIERS:
            if isinstance(value := event.get(key), str) and re.fullmatch(r'[A-Za-z0-9_.:-]{1,256}', value):
                item[key] = value
        refs = event.get('references')
        if isinstance(refs, dict):
            item['references'] = {key: value for key, value in refs.items()
                if key in _REFERENCE_KINDS and _is_logical_reference(key, value)}
        safe.append(item)
    return safe


class EstimatedCost(TypedDict):
    amount: float
    currency: Literal['USD']
    source: Literal['sdk_catalog']
    status: Literal['estimated']


class UsageDetails(TypedDict):
    provider: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int | None
    estimated_cost: EstimatedCost | None


def _identity(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}', value) else None


def project_usage_details(result: dict) -> UsageDetails:
    """Additive Trace contract, persisted in result_json; no schema migration.

    GET /api/assistant/turns/{turn_id}/trace and read_agent_run_trace share
    this projection and the existing owned-conversation authorization. Null
    means unknown. Tokens come only from the persisted usage receipt; latency
    is the sum of observed SDK assistant message intervals, excluding tools,
    compaction and backoff (not time-to-first-token or turn wall duration).
    Cost is an explicit SDK catalog estimate in USD, never a billed amount.
    Old turns are not backfilled from current settings or model prices.
    """
    details = result.get('usage_details') if isinstance(result.get('usage_details'), dict) else {}
    usage = result.get('provider_usage') if result.get('usage_status') in {'known', 'estimated'} else None
    usage = usage if isinstance(usage, dict) else {}
    def token(key):
        value = usage.get(key)
        return value if type(value) is int and value >= 0 else None
    latency = details.get('latency_ms')
    if type(latency) is not int or latency < 0:
        latency = None
    cost = details.get('estimated_cost')
    amount = cost.get('amount') if isinstance(cost, dict) else None
    if (type(amount) not in {int, float} or not math.isfinite(amount) or amount <= 0
            or cost.get('currency') != 'USD' or cost.get('source') != 'sdk_catalog'
            or cost.get('status') != 'estimated'):
        cost = None
    else:
        cost = {'amount': amount, 'currency': 'USD', 'source': 'sdk_catalog', 'status': 'estimated'}
    return {'provider': _identity(result.get('provider')), 'model': _identity(result.get('model')),
            'input_tokens': token('input'), 'output_tokens': token('output'),
            'latency_ms': latency, 'estimated_cost': cost}


def _attempt_evidence_missing(receipt, attempts):
    events = receipt.get('trace_events')
    if isinstance(events, list) and any(isinstance(event, dict) and event.get('type') == MODEL_ATTEMPT_EVIDENCE_MISSING
                                       for event in events):
        return True
    has_usage = receipt.get('provider_usage') is not None or receipt.get('usage_status') in ('known', 'estimated')
    if 'model_attempts' not in receipt:
        response = receipt.get('response')
        provider = _identity(receipt.get('provider')) or (_identity(response.get('provider')) if isinstance(response, dict) else None)
        return has_usage or bool(provider and provider not in ('local', 'ollama', 'lmstudio'))
    raw = receipt['model_attempts']
    if not isinstance(raw, list):
        return True
    if not raw:
        return has_usage
    identities = {row['id'] for row in attempts}
    return any(not isinstance(row, dict) or not isinstance(row.get('id'), str) or row['id'] not in identities
               for row in raw)


def _mark_attempt_evidence_missing(receipt):
    events = receipt.get('trace_events')
    events = events if isinstance(events, list) else []
    if not any(isinstance(event, dict) and event.get('type') == MODEL_ATTEMPT_EVIDENCE_MISSING for event in events):
        receipt['trace_events'] = [*events, {'type': MODEL_ATTEMPT_EVIDENCE_MISSING}]


def runtime_receipt_fields(value: object, *, keep_attempt_evidence=False, legacy_attempt_ids=False) -> dict:
    if not isinstance(value, dict):
        return {}
    fields = {key: value[key] for key in RUNTIME_RECEIPT_FIELDS if key in value}
    for key in ('provider', 'model'):
        if not _identity(fields.get(key)):
            fields.pop(key, None)
    attempts = public_attempts(value.get('model_attempts'), keep_evidence=keep_attempt_evidence,
                              legacy_ids=legacy_attempt_ids)
    incomplete = _attempt_evidence_missing(value, attempts)
    if 'trace_events' in fields:
        fields['trace_events'] = safe_runtime_trace_events(fields['trace_events'])
        if not fields['trace_events']:
            fields.pop('trace_events')
    if incomplete:
        _mark_attempt_evidence_missing(fields)
    if attempts or (value.get('model_attempts') == [] and not incomplete):
        fields['model_attempts'] = attempts
    if 'usage_details' in fields:
        fields['usage_details'] = project_usage_details(fields)
    return fields


def append_runtime_receipt(first: dict, following: dict, *, legacy_attempt_ids=False) -> dict:
    if first.get('session_id') and following.get('session_id') and first['session_id'] != following['session_id']:
        merged = {**first, 'provider_usage': None, 'usage_status': 'unknown', 'usage_details': None}
        _mark_attempt_evidence_missing(merged)
        return merged
    saved = public_attempts(first.get('model_attempts'), keep_evidence=True, legacy_ids=legacy_attempt_ids)
    incoming = public_attempts(following.get('model_attempts'), keep_evidence=True, legacy_ids=legacy_attempt_ids)
    left_missing = _attempt_evidence_missing(first, saved)
    right_missing = _attempt_evidence_missing(following, incoming)
    incomplete = left_missing or right_missing
    attempts = public_attempts(saved + incoming, keep_evidence=True, legacy_ids=legacy_attempt_ids)
    overlap = not {row['id'] for row in saved}.isdisjoint(row['id'] for row in incoming)
    conflict = any(row.get('_usage_conflict') for row in attempts)
    if overlap and not conflict and not incomplete:
        def accounting(rows):
            return [(row['id'], row['usage_status'], row['provider_usage'], row['estimated_usd']) for row in rows]

        if accounting(attempts) == accounting(saved):
            return first if attempts == saved else {**first, 'model_attempts': attempts}
    merged = {**first, **following}
    if attempts or ('model_attempts' in merged and not incomplete):
        merged['model_attempts'] = attempts
    else:
        merged.pop('model_attempts', None)
    left, right = first.get('provider_usage'), following.get('provider_usage')
    status = first.get('usage_status')
    observed = None
    if first.get('model_attempts') == [] and not left_missing:
        observed = following
    elif following.get('model_attempts') == [] and not right_missing:
        observed = first
    if overlap or conflict:
        merged.update(provider_usage=None, usage_status='unknown', usage_details=None)
    elif observed is not None:
        for key in ('provider_usage', 'usage_status', 'usage_details'):
            if key in observed:
                merged[key] = observed[key]
            else:
                merged.pop(key, None)
    elif status in {'known', 'estimated'} and status == following.get('usage_status') and left and right:
        merged['provider_usage'] = {key: left[key] + right[key] for key in left.keys() & right.keys()}
        if not merged['provider_usage']:
            merged['usage_status'] = 'unknown'
    else:
        merged.update(provider_usage=None, usage_status='unknown')
    # Mixed-model chains cannot be attributed to the final model alone.
    for key in ('provider', 'model'):
        merged[key] = observed.get(key) if observed is not None else (first.get(key) if first.get(key) == following.get(key) else None)
    if observed is None and not overlap and not conflict and ('usage_details' in first or 'usage_details' in following):
        ld, rd = project_usage_details(first), project_usage_details(following)
        latency = (ld['latency_ms'] + rd['latency_ms']
                   if ld['latency_ms'] is not None and rd['latency_ms'] is not None else None)
        lc, rc = ld['estimated_cost'], rd['estimated_cost']
        cost = {**lc, 'amount': lc['amount'] + rc['amount']} if lc and rc else None
        merged['usage_details'] = {'latency_ms': latency, 'estimated_cost': cost}
        merged['usage_details'] = project_usage_details(merged)
    events = [*safe_runtime_trace_events(first.get('trace_events')), *safe_runtime_trace_events(following.get('trace_events'))]
    if events:
        merged['trace_events'] = [{**event, 'step': index} for index, event in enumerate(events, 1)]
    else:
        merged.pop('trace_events', None)
    if incomplete:
        _mark_attempt_evidence_missing(merged)
    return merged


def project_usage_ledger(turns: list[dict]) -> dict:
    """Aggregate persisted provider receipts across a conversation.

    Only explicit provider usage is summed. Estimated values remain separate
    and unknown turns never contribute zeroes or inferred costs.
    """
    measured, estimated = {}, {}
    counts = {'known': 0, 'estimated': 0, 'unknown': 0}
    for turn in turns:
        result = turn.get('result') if isinstance(turn.get('result'), dict) else {}
        response = result.get('response')
        saved_edit = result.get('completed_local_edit')
        unchanged = result.get('local_unchanged')
        verified_local_target = isinstance(unchanged, dict) and all(
            isinstance(value := unchanged.get(key), str) and value.strip()
            for key in ('timeline_version_id', 'target')
        )
        # A verified local result still counts as a conversation turn. Preserve
        # any original model receipt, including one with unknown usage.
        if (result.get('kind') == 'task_turn'
                and isinstance(response, dict) and response.get('provider') == 'local'
                and ((isinstance(saved_edit, dict) and saved_edit) or verified_local_target)
                and result.get('model_attempts') in (None, [])
                and all(result.get(key) is None for key in
                        ('session_id', 'provider', 'model', 'usage_status', 'provider_usage', 'usage_details'))):
            continue
        status = result.get('usage_status')
        usage = result.get('provider_usage') if isinstance(result.get('provider_usage'), dict) else None
        values = {key: value for key, value in (usage or {}).items()
                  if key in {'input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens'}
                  and type(value) is int and value >= 0}
        if status not in {'known', 'estimated'} or not values:
            counts['unknown'] += 1
            continue
        counts[status] += 1
        target = measured if status == 'known' else estimated
        for key, value in values.items():
            target[key] = target.get(key, 0) + value
    return {'turn_count': len(turns), 'usage_status_counts': counts,
            'measured_usage': measured or None, 'estimated_usage': estimated or None}


def _opaque(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return hashlib.sha256(value.encode('utf-8')).hexdigest()[:20]


def _references(event: dict) -> list[dict]:
    values = {}
    for key, kind in _REFERENCE_KINDS.items():
        raw = event.get(key)
        if raw is None and isinstance(event.get('trace_references'), dict):
            raw = event['trace_references'].get(key)
        ref = _opaque(raw) if _is_logical_reference(key, raw) else None
        if ref:
            values[(kind, ref)] = {'kind': kind, 'ref': ref}
    return list(values.values())


def _nested_references(value: object, *, depth: int = 0) -> list[dict]:
    if depth > 5 or not isinstance(value, dict):
        return []
    refs = []
    for key, item in value.items():
        kind = _REFERENCE_KINDS.get(key)
        ref = _opaque(item) if kind and _is_logical_reference(key, item) else None
        if ref:
            refs.append({'kind': kind, 'ref': ref})
        elif isinstance(item, dict):
            refs.extend(_nested_references(item, depth=depth + 1))
        elif isinstance(item, list):
            for child in item[:16]:
                refs.extend(_nested_references(child, depth=depth + 1))
    return refs


def _iso_time(value: object) -> str | None:
    if not isinstance(value, (int, float)) or value < 0:
        return None
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat()


def _duration_between(start: object, end: object) -> int | None:
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        delta = datetime.fromisoformat(end.replace('Z', '+00:00')) - datetime.fromisoformat(start.replace('Z', '+00:00'))
    except ValueError:
        return None
    return max(0, int(delta.total_seconds() * 1000))


def _project_runtime_events(events: list[dict], turn_id: str) -> tuple[list[dict], str | None, str | None, int | None, str | None, int, list[dict]]:
    projected, opened, associations = [], {}, []
    started_ms = ended_ms = None
    failure_class = None
    retries = 0
    for source in events:
        if not isinstance(source, dict) or not isinstance(source.get('type'), str):
            continue
        event_type = source['type']
        at_ms = source.get('at_ms')
        if isinstance(at_ms, (int, float)):
            started_ms = at_ms if started_ms is None else min(started_ms, at_ms)
            ended_ms = at_ms if ended_ms is None else max(ended_ms, at_ms)
        refs = _nested_references(source)
        associations.extend(refs)
        item = {'step': source.get('step'), 'type': event_type, 'at': _iso_time(at_ms)}
        if isinstance(source.get('event_id'), str):
            item['event_id'] = _opaque(source['event_id'])
        if isinstance(source.get('parent_event_id'), str):
            item['parent_event_id'] = _opaque(source['parent_event_id'])
        if source.get('tool_call_id') is not None:
            item['tool_call_ref'] = _opaque(str(source['tool_call_id']))
        if source.get('tool_name') is not None and isinstance(source.get('tool_name'), str):
            item['tool_name'] = source['tool_name']
        status = source.get('status')
        if isinstance(status, str):
            item['status'] = status
        if isinstance(source.get('failure_class'), str):
            item['failure_class'] = source['failure_class']
            failure_class = failure_class or source['failure_class']
        if refs:
            item['associations'] = refs
        if event_type == 'retry':
            retries += 1
        correlation = ('tool' if event_type in {'tool_start', 'tool_end'} else 'compaction',
                       str(source.get('tool_call_id') or ''))
        if event_type in {'tool_start', 'compaction_start'}:
            opened[correlation] = at_ms
        elif event_type in {'tool_end', 'compaction_end'}:
            begin = opened.pop(correlation, None)
            if type(source.get('duration_ms')) is int:
                item['duration_ms'] = source['duration_ms']
            elif isinstance(begin, (int, float)) and isinstance(at_ms, (int, float)):
                item['duration_ms'] = max(0, int(at_ms - begin))
        projected.append(item)
    duration = int(ended_ms - started_ms) if isinstance(started_ms, (int, float)) and isinstance(ended_ms, (int, float)) else None
    deduped = list({(item['kind'], item['ref']): item for item in associations}.values())
    # Keep the complete projected stream here.  Pagination is applied by
    # ``project_turn_trace`` after usage, association, and duration metadata
    # have been calculated; slicing at this layer would make events older
    # than the first 200 permanently unreachable.
    return projected, _iso_time(started_ms), _iso_time(ended_ms), duration, failure_class, retries, deduped


def project_evidence_candidates(turn: dict) -> list[dict]:
    """Project future reviewer candidates without creating a reviewer runtime."""
    candidates = []
    for event in turn.get('events') or []:
        if not isinstance(event, dict) or event.get('type') != 'evidence_candidate':
            continue
        kind = event.get('reviewer_kind')
        candidate_id = _opaque(event.get('candidate_id'))
        status = event.get('status')
        if kind not in REVIEWER_KINDS or not candidate_id or status not in {'pending', 'accepted', 'rejected', 'unknown'}:
            continue
        source_refs = event.get('source_refs') if isinstance(event.get('source_refs'), list) else []
        candidates.append({'reviewer_kind': kind, 'candidate_ref': candidate_id, 'status': status,
                           'source_refs': [_opaque(value) for value in source_refs
                                           if _opaque(value)]})
    return candidates


def project_turn_trace(turn: dict, *, before: int | None = None, limit: int = 200) -> dict:
    """Project one persisted turn into a redacted diagnostic trace."""
    events = turn.get('events') or []
    result = turn.get('result') if isinstance(turn.get('result'), dict) else {}
    requested_usage_status = result.get('usage_status')
    legacy_compaction_usage = requested_usage_status is None and 'model_attempts' not in result
    projected = []
    tool_counts = {}
    provider_usage = {}
    usage_status = 'unknown'
    usage_source = None
    compactions = 0
    business_events = []
    associations = [{'kind': 'conversation', 'ref': _opaque(turn.get('conversation_id'))},
                    {'kind': 'turn', 'ref': _opaque(turn.get('id'))}]
    associations = [item for item in associations if item['ref']]
    for event in events:
        if not isinstance(event, dict):
            continue
        event_type = event.get('type')
        if event_type == 'business_result':
            # These are repository-backed receipts, including late results
            # after the model settled. Never derive them from model text.
            refs = _nested_references(event)
            associations.extend(refs)
            item = {'type': 'business_result', 'status': event.get('status'),
                    'associations': refs}
            if isinstance(event.get('event_id'), str):
                item['event_id'] = _opaque(event['event_id'])
            failure = event.get('failure')
            if isinstance(failure, dict):
                item['failure'] = {key: failure[key] for key in ('submission_effect',)
                                   if failure.get(key) in {'unknown', 'not_submitted', 'rejected'}}
            business_events.append(item)
            continue
        if event_type == 'context_compaction':
            compactions += 1
            # Attempt receipts may survive a stop without a final usage receipt.
            # Keep their counts separate from compaction samples.
            if legacy_compaction_usage and isinstance(event.get('provider_usage'), dict):
                sample = {key: value for key, value in event['provider_usage'].items()
                          if key in {'input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens'}
                          and type(value) is int and value >= 0}
                if any(sample.values()):
                    for key, value in sample.items():
                        provider_usage[key] = provider_usage.get(key, 0) + value
                    usage_status, usage_source = 'known', 'compaction'
            projected.append({
                'type': event_type,
                'status': event.get('status'),
                'trigger': event.get('trigger'),
                'failure_origin': event.get('failure_origin'),
            })
            continue
        if event_type not in {'tool_start', 'tool_end'}:
            continue
        label = event.get('label') if isinstance(event.get('label'), str) else '助手操作'
        item = {'type': event_type, 'tool_id': event.get('tool_id'), 'label': label}
        refs = _references(event)
        if refs:
            item['associations'] = refs
            associations.extend(refs)
        if event.get('tool_id') is not None:
            item['tool_call_ref'] = _opaque(f"{turn.get('id')}:{event.get('tool_id')}")
        if event_type == 'tool_end':
            item['ok'] = bool(event.get('ok'))
            failure = event.get('failure')
            if isinstance(failure, dict):
                item['failure'] = {key: failure[key] for key in ('error', 'code', 'stage', 'submission_effect') if key in failure}
            tool_counts[label] = tool_counts.get(label, 0) + 1
        projected.append(item)
    runtime_events = safe_runtime_trace_events(result.get('trace_events'))
    runtime_projected, started_at, ended_at, runtime_duration, runtime_failure, retries, runtime_associations = _project_runtime_events(runtime_events, turn.get('id'))
    if runtime_projected:
        projected = runtime_projected
    else:
        started_at, ended_at = turn.get('created_at'), turn.get('updated_at')
        runtime_duration = _duration_between(started_at, ended_at)
    projected.extend(business_events)
    associations.extend(runtime_associations)
    associations.extend(_nested_references(result))
    result_usage = result.get('provider_usage') if isinstance(result.get('provider_usage'), dict) else None
    usage_details = project_usage_details(result)
    if requested_usage_status in {'known', 'estimated'} and result_usage:
        provider_usage = {key: value for key, value in result_usage.items()
                          if key in {'input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens'}
                          and type(value) is int and value >= 0}
        if provider_usage:
            usage_status = requested_usage_status
            usage_source = 'provider' if usage_status == 'known' else 'local_estimate'
    deduped = list({(item['kind'], item['ref']): item for item in associations}.values())
    business = result.get('continuation') if isinstance(result.get('continuation'), dict) else {}
    business_status = business.get('status') if isinstance(business.get('status'), str) else None
    total_event_count = len(projected)
    end = total_event_count if before is None else min(max(before, 0), total_event_count)
    start = max(0, end - limit)
    visible_events = projected[start:end]
    return {
        'turn_id': turn['id'],
        'conversation_id': turn['conversation_id'],
        'session_id': result.get('session_id') if isinstance(result.get('session_id'), str) else None,
        'status': turn['status'],
        'sequence': turn['sequence'],
        'created_at': turn['created_at'],
        'updated_at': turn['updated_at'],
        'events': visible_events,
        'event_count': total_event_count,
        'events_returned': len(visible_events),
        'next_before': start if start > 0 else None,
        'tool_counts': tool_counts,
        'compaction_count': compactions,
        'provider_usage': provider_usage or None,
        'provider': usage_details['provider'],
        'model': usage_details['model'],
        'usage_details': usage_details,
        'input_tokens': usage_details.get('input_tokens') if usage_details else None,
        'output_tokens': usage_details.get('output_tokens') if usage_details else None,
        'latency_ms': usage_details.get('latency_ms') if usage_details else None,
        'estimated_cost': usage_details.get('estimated_cost') if usage_details else None,
        'usage_status': usage_status,
        'usage_source': usage_source,
        'associations': deduped,
        'business_status': business_status,
        'evidence_candidates': project_evidence_candidates(turn),
        'started_at': started_at,
        'ended_at': ended_at,
        'duration_ms': runtime_duration,
        'failure_class': runtime_failure,
        'retry_count': retries,
        'model_attempts': public_attempts(result.get('model_attempts')),
        'usage_ledger': turn.get('usage_ledger') if isinstance(turn.get('usage_ledger'), dict) else None,
    }
