"""Public outcome of an original-source creation attempt."""

SOURCE_TASK_CREATE_TOOLS = frozenset({"create_source_task", "create_evidence_source_task"})


def source_task_failure_message(failure):
    headline = {
        "not_submitted": "创建原片作品的请求未提交。",
        "rejected": "创建原片作品的请求被拒绝。",
    }.get(failure.get("submission_effect"), "原片作品的创建结果仍待核实。")
    return headline + (failure.get("reason") or "")
