"""Fixed references to methods supplied by the editing resource catalog."""
from __future__ import annotations

from app.assistant.references import AssistantReferenceConflict
from app.editing_resource_catalog import packaged_skill_resources


def validate_skill_reference(reference: dict) -> dict:
    resource = next((item for item in packaged_skill_resources() if item.name == reference["skill_name"]), None)
    if resource is None:
        raise AssistantReferenceConflict("该制作技能未随当前版本提供，请从技能目录重新选择。")
    requirements = resource.runtime_requirements
    if resource.status != "connected" or "read_creation_skill" not in resource.entrypoints:
        raise AssistantReferenceConflict(str(requirements.get("status_reason") or "该制作技能当前仅供参考，不能选入本轮。"))
    if requirements.get("skill_version") != reference["version"]:
        raise AssistantReferenceConflict("制作技能版本已变化，请重新选择；原引用未改绑。")
    return {**reference, "label": requirements.get("label") or resource.name}


def skill_references(context: dict) -> list[dict]:
    reference = context.get("selected_reference")
    items = reference["items"] if reference and reference["kind"] == "selection" else [reference] if reference else []
    return [item for item in items if item["kind"] == "skill"]


def project_skill_usage(turn: dict, selections: list[tuple[str | None, dict]], safe_text) -> list[dict]:
    """A real, version-matched method read is the adoption fact for this turn."""
    reads = {(read.get("input_id"), read["skill_name"], read["version"]) for event in turn["events"]
             if event.get("type") == "tool_end" and event.get("ok") is True
             if (read := event.get("skill_read"))}
    chosen: dict[tuple[str, str], tuple[dict, bool]] = {}
    for input_id, item in selections:
        key = (item["skill_name"], item["version"])
        chosen[key] = (item, (input_id, *key) in reads or chosen.get(key, (None, False))[1])
    return [{**item, "label": safe_text(item["label"]),
             "status": "read" if read else "pending" if turn["status"] == "running" else "not_read"}
            for item, read in chosen.values()]
