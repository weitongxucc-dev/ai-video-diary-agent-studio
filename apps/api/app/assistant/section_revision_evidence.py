"""Read only the fixed page citations selected in the consumed task input."""


def has_referenced_shot(references):
    return (sum(item["kind"] == "shot" for item in references) == 1
            and any(item["kind"] == "knowledge" for item in references)
            and all(item["kind"] in {"shot", "knowledge"} for item in references))


def selected_knowledge_pages(context, page=None):
    references = list((context.get("target_snapshot") or {}).get("selected_references", []))
    if page is not None:
        index, locator = page["reference_index"], page["locator"]
        readable_refs = [ref for ref in references if ref["kind"] not in {"turn_pdf", "turn_video"}]
        if not 1 <= index <= len(readable_refs):
            raise ValueError("资料页须属于本轮引用的固定版本。")
        document = readable_refs[index - 1]
        if document["kind"] != "knowledge" or document.get("locator") not in (None, locator):
            raise ValueError("资料页不在本轮引用范围内。")
        references.append({**document, "locator": locator})
    if context.get("knowledge_reference"):
        references.append({"kind": "knowledge", **context["knowledge_reference"]})
    identities = dict.fromkeys((item["knowledge_item_id"], item["version"], item["locator"])
        for item in references if item["kind"] == "knowledge" and item.get("locator"))
    return [{"object_id": item_id, "version_or_identity": version, "locator": locator}
            for item_id, version, locator in identities]
