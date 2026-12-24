def material_tool_selection(selection: dict[str, str] | None) -> dict[str, str] | None:
    """Project an admitted material binding into the Pi tool input contract."""
    if selection is None:
        return None
    return {
        "scope": selection["scope"],
        "assetId": selection["asset_id"],
        **({"segmentId": selection["segment_id"]} if selection["scope"] == "segment" else {}),
        **({"expectedUpdatedAt": selection["expected_updated_at"]} if "expected_updated_at" in selection else {}),
        **({"expectedSegmentUpdatedAt": selection["expected_segment_updated_at"]} if "expected_segment_updated_at" in selection else {}),
    }
