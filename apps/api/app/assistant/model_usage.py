"""Public, receipt-only model accounting. Field allowlists exclude provider payloads."""
import json
import math
import re
from typing import Literal

TOKEN_FIELDS = ('input', 'output', 'cacheRead', 'cacheWrite', 'totalTokens')
STATUSES = ('succeeded', 'failed', 'interrupted', 'unknown')
USAGE_STATUSES = ('known', 'estimated', 'unknown')
DiagnosticReason = Literal['tool_rejected', 'tool_failed', 'provider_error', 'timeout',
                           'production_failed', 'failure_unknown', 'output_not_checked', 'production_interrupted', 'production_recovered',
                           'reply_only']


def diagnostic_reasons(turn, attempts, interruption):
    runtime = json.loads(turn.get('runtime_failures') or '[]')
    reasons = []
    rejected = turn.get('tool_rejected')
    if rejected:
        reasons.append('tool_rejected')
    # A generic runtime failure can be the same refusal recorded by the business tool.
    if turn.get('tool_failed') or (not rejected and any(code in runtime for code in ('tool_failed', 'business_tool_failed'))):
        reasons.append('tool_failed')
    if 'provider_error' in runtime or any(
            attempt['status'] == 'failed' and (attempt['http_status'] or 0) >= 400 for attempt in attempts):
        reasons.append('provider_error')
    if 'timeout' in runtime:
        reasons.append('timeout')
    if turn.get('bound_production') and turn.get('production_status') == 'failed':
        reasons.append('production_failed')
    if turn.get('turn_status') == 'failed' and not reasons:
        reasons.append('failure_unknown')
    if (turn.get('bound_production') and turn.get('waiting_reason') == 'output_not_checked'
            and turn.get('production_status') == 'succeeded'
            and turn.get('video_ready') == 1 and turn.get('checkpoint_type') in (None, 'null')):
        reasons.append('output_not_checked')
    if interruption:
        reasons.append('production_interrupted')
        if interruption['version'] is not None:
            reasons.append('production_recovered')
    if turn.get('reply_only'):
        reasons.append('reply_only')
    return reasons


def _model(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}', value) else None


def _natural(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _attempt_id(value):
    return value if isinstance(value, str) and re.fullmatch(r'[0-9a-f-]{36}:[1-9][0-9]*', value) else None


def _request_id(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}', value) else None


def measured_tokens(value):
    if isinstance(value, dict):
        counts = {key: value[key] for key in TOKEN_FIELDS if _natural(value.get(key)) is not None}
        if any(counts.values()):
            return counts
    return None


def public_attempts(raw):
    rows = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not (identity := _attempt_id(item.get('id'))):
            continue
        usage = measured_tokens(item.get('provider_usage'))
        cost = item.get('estimated_usd')
        status = item.get('http_status')
        usage_status = item.get('usage_status') if item.get('usage_status') in USAGE_STATUSES else (
            'known' if usage is not None else 'unknown'
        )
        try:
            attempt_number = int(identity.rsplit(':', 1)[1])
        except (TypeError, ValueError):
            attempt_number = None
        rows[identity] = {'id': identity, 'retry_of': _attempt_id(item.get('retry_of')),
            'attempt_number': attempt_number,
            'request_id': _request_id(item.get('request_id') or item.get('provider_request_id')),
            'connection': _model(item.get('connection')), 'provider': _model(item.get('provider')), 'model': _model(item.get('model')),
            'response_model': _model(item.get('response_model')),
            'status': item.get('status') if item.get('status') in STATUSES else 'unknown',
            'usage_status': usage_status,
            'provider_usage': usage,
            'estimated_usd': cost if type(cost) in (int, float) and math.isfinite(cost) and cost > 0 else None,
            'http_status': status if type(status) is int and 100 <= status <= 599 else None,
            **{key: _natural(item.get(key)) for key in ('started_at_ms', 'first_text_ms', 'latency_ms')}}
    return list(rows.values())


def report_usage(turns, scope_visible, group_by, selected, offset, limit, failure_reason: DiagnosticReason | None = None):
    groups, details, seen = {}, [], set()
    count = 0
    visible = {}

    def allowed(kind, identity):
        key = kind, identity
        if key not in visible:
            visible[key] = scope_visible(kind, identity)
        return visible[key]

    for turn in turns:
        if not allowed(turn['scope_kind'], turn['scope_id']):
            continue
        task = turn['scope_id'] if turn['scope_kind'] == 'task' else turn['adopted_task']
        if task and not allowed('task', task):
            continue
        attempts = json.loads(turn['attempts'] or '[]')
        budgets = json.loads(turn.get('budgets') or '{}')
        rows = public_attempts(attempts)
        interruption = json.loads(turn['production_interruption']) if turn.get('production_interruption') else None
        reasons = diagnostic_reasons(turn, rows, interruption)
        if failure_reason and failure_reason not in reasons:
            continue
        dimensions = {'day': turn['created_at'][:10], 'task': task, 'conversation': turn['conversation_id']}
        if not rows:
            historical = measured_tokens(json.loads(turn['provider_usage'] or 'null')) if turn['usage_status'] == 'known' else None
            if turn['attempts'] is None or failure_reason or (attempts == [] and historical is not None):
                rows = [{'id': None, 'provider': _model(turn['provider']), 'model': _model(turn['model']),
                         'request_id': None, 'attempt_number': None,
                         'usage_status': turn.get('usage_status') if turn.get('usage_status') in USAGE_STATUSES else 'unknown',
                         'provider_usage': historical, 'diagnostic_only': historical is None}]
        for row in reversed(rows):
            identity = row['id']
            if identity:
                if identity in seen:
                    continue
                seen.add(identity)
            key = {**dimensions, 'provider': row['provider'], 'model': row['model'], 'connection': row.get('connection')}[group_by]
            group = groups.setdefault(key, {'key': key, 'attempts': 0, 'measured': 0, 'succeeded': 0,
                'failed': 0, 'unknown': 0, 'retry_count': 0,
                'usage_status_counts': {status: 0 for status in USAGE_STATUSES},
                'latency_samples': 0, 'latency_sum_ms': 0, 'historical_turns': 0, 'tokens': {}, 'historical_tokens': {}})
            if identity:
                group['attempts'] += 1
                group['measured'] += int(row['provider_usage'] is not None)
                group['succeeded'] += int(row['status'] == 'succeeded')
                group['failed'] += int(row['status'] == 'failed')
                group['unknown'] += int(row['status'] in {'unknown', 'interrupted'})
                group['retry_count'] += int(row.get('retry_of') is not None)
                group['usage_status_counts'][row['usage_status']] += 1
                if row['latency_ms'] is not None:
                    group['latency_samples'] += 1
                    group['latency_sum_ms'] += row['latency_ms']
            elif not row.get('diagnostic_only'):
                group['historical_turns'] += 1
            totals = group['tokens'] if identity else group['historical_tokens']
            for field, tokens in (row['provider_usage'] or {}).items():
                totals[field] = totals.get(field, 0) + tokens
            if selected is None or (selected or None) == key:
                if offset <= count < offset + limit:
                    details.append({**row, **dimensions, 'turn_id': turn['turn_id'], 'sequence': turn['sequence'],
                                    **({'budget': budgets[identity]} if identity in budgets else {}),
                                    'task_conversation': turn['scope_kind'] == 'task',
                                    **({'production_interruption': interruption} if interruption else {}),
                                    'turn_status': turn.get('turn_status'), 'diagnostic_reasons': reasons})
                count += 1
    return {'groups': list(groups.values()), 'details': details, 'count': count}
