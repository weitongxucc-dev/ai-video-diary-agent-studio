import pytest
from app.editing_resource_catalog import editing_resource_catalog
from app.materials.resource_catalog_bridge import persist_catalog_resource
from app.materials.resource_governance import (
    ResourceManifestConflict,
    ResourceUsageRecord,
)
from app.production import ProductionRepository


def test_catalog_version_and_adapter_status_round_trip_through_shared_governance(tmp_path):
    repo = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    catalog = editing_resource_catalog()
    connected = next(item for item in catalog.resources if item.id == "openfilm:sound-glass-pulse")
    catalog_only = next(item for item in catalog.resources if item.id == "skill:ffmpeg-skill")
    saved = persist_catalog_resource(connected, workspace_id="workspace-a", governance=repo.resource_governance)
    assert saved.resource_version == "1"
    assert saved.state == "connected"
    assert saved.metadata["catalog_status"] == "connected"
    assert saved.metadata["adapter_status"] == "connected"
    assert saved.source_revision["revision"] == connected.provenance[0].revision
    assert saved.licenses[0].identifier == "CC0-1.0"
    catalog_only_saved = persist_catalog_resource(catalog_only, workspace_id="workspace-a", governance=repo.resource_governance)
    assert catalog_only_saved.state == "catalog_only"
    assert catalog_only_saved.metadata["catalog_status"] == "catalog_only"
    assert repo.resource_governance.get_manifest("workspace-a", saved.id).digest == saved.digest


def test_catalog_only_and_planned_statuses_cannot_become_executable_usage(tmp_path):
    repo = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    catalog = editing_resource_catalog()
    catalog_only = next(item for item in catalog.resources if item.id == "skill:ffmpeg-skill")
    saved = persist_catalog_resource(catalog_only, workspace_id="workspace-a", governance=repo.resource_governance)
    assert saved.state == "catalog_only"
    with pytest.raises(ValueError, match="不能进入任务"):
        repo.resource_governance.record_usage(ResourceUsageRecord(
            "usage-catalog-only", "workspace-a", saved.id, saved.resource_version, "adopted", task_id="task"))


def test_catalog_manifest_workspace_isolation_and_version_lock(tmp_path):
    repo = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    resource = next(item for item in editing_resource_catalog().resources if item.id == "openfilm:sound-glass-pulse")
    saved = persist_catalog_resource(resource, workspace_id="workspace-a", governance=repo.resource_governance)
    with pytest.raises(KeyError):
        repo.resource_governance.get_manifest("workspace-b", saved.id)
    changed = resource.model_copy(update={"runtime_requirements": {**resource.runtime_requirements, "changed": True}})
    with pytest.raises(ResourceManifestConflict):
        persist_catalog_resource(changed, workspace_id="workspace-a", governance=repo.resource_governance)


def test_repository_sync_materializes_the_catalog_without_cross_workspace_leakage(tmp_path):
    repo = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    catalog = editing_resource_catalog()
    saved = repo.sync_resource_catalog("workspace-a", catalog)
    assert len(saved) == len(catalog.resources)
    assert len(repo.resource_governance.list_manifests("workspace-a")) == len(catalog.resources)
    assert repo.resource_governance.list_manifests("workspace-b") == []
    again = repo.sync_resource_catalog("workspace-a", catalog)
    assert [item.digest for item in again] == [item.digest for item in saved]


def test_transition_manifest_round_trip_keeps_provenance_and_binds_timeline_usage(tmp_path):
    repo = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    resource = next(item for item in editing_resource_catalog().resources
                    if item.id == "openfilm:transition-glitch")
    saved = persist_catalog_resource(resource, workspace_id="workspace-a", governance=repo.resource_governance)
    assert saved.resource_kind == "transition"
    assert saved.state == "connected"
    assert saved.resource_version == str(resource.version)
    assert saved.source_revision == {"repository": resource.provenance[0].repository,
                                     "revision": resource.provenance[0].revision}
    assert {license_item.identifier for license_item in saved.licenses} == {"CC0-1.0"}
    assert saved.metadata["provenance"] == [entry.model_dump(mode="json") for entry in resource.provenance]

    # The persisted usage edge is what binds the adopted version to a task and
    # its concrete timeline version; a later reader resolves the same manifest.
    repo.resource_governance.record_usage(ResourceUsageRecord(
        "usage-transition-timeline", "workspace-a", saved.id, saved.resource_version, "timeline",
        task_id="task-a", timeline_version_id="timeline-a-1"))
    history = repo.resource_governance.provenance_for_task("workspace-a", "task-a",
                                                           timeline_version_id="timeline-a-1")
    assert [item["usage"]["stage"] for item in history] == ["timeline"]
    assert history[0]["manifest"]["resource_id"] == "openfilm:transition-glitch"
    assert history[0]["manifest"]["metadata"]["provenance"][1]["source_sha256"] == \
        resource.provenance[1].source_sha256
    assert repo.resource_governance.get_manifest("workspace-a", saved.id).digest == saved.digest


def test_failed_transition_install_cannot_be_recorded_as_timeline_usage(tmp_path):
    repo = ProductionRepository(tmp_path / "production.sqlite", tmp_path / "library")
    resource = next(item for item in editing_resource_catalog().resources
                    if item.id == "openfilm:transition-glitch")
    failed = resource.model_copy(update={"status": "failed", "runtime_requirements": {
        **resource.runtime_requirements, "runnable": False,
        "status_reason": "转场资源不可用：运行时文件缺失（overlay.css）",
        "repair_action": "恢复打包资源后重新读取资源目录。"}})
    saved = persist_catalog_resource(failed, workspace_id="workspace-a", governance=repo.resource_governance)
    assert saved.state == "candidate"
    with pytest.raises(ValueError, match="不能进入任务"):
        repo.resource_governance.record_usage(ResourceUsageRecord(
            "usage-failed-transition", "workspace-a", saved.id, saved.resource_version, "timeline",
            task_id="task-a", timeline_version_id="timeline-a-1"))

