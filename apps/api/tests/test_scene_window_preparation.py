from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.host_resource_probes import (
    HostBudget, HostResourceDecision, HostResourceProbe,
    SCENE_PREPARATION_UNIT, scene_resources_digest,
)
from app.schemas import DevicePreparationRequest
from test_host_resource_probes import _scene_budget, _scene_resources


@pytest.mark.parametrize('bootstrap', [False, True])
def test_scene_preparation_budget_admits_only_the_sealed_owner_and_resources(tmp_path, monkeypatch, bootstrap):
    resources = _scene_resources()
    scene_id, plan_id = '1' * 32, '2' * 32
    scene = SimpleNamespace(id=scene_id, owner_type='material_asset', owner_id='asset',
                            unit_key='scene-window:v1:0:input', resources=resources)
    preparation = SimpleNamespace(id='3' * 32, owner_type='device_preparation', owner_id=plan_id,
                                  unit_key=SCENE_PREPARATION_UNIT, resources=resources)
    budget = replace(_scene_budget(), bound_request_id=None if bootstrap else scene_id,
                     bootstrap_plan_id=plan_id if bootstrap else None,
                     bound_resources_digest=scene_resources_digest(resources))
    probe = HostResourceProbe(tmp_path / 'db.sqlite', disk_paths=(tmp_path,),
        budget=HostBudget(100, 1, None, 1, None, 1, scene_window=budget))
    monkeypatch.setattr(probe, '_sample', lambda sealed: HostResourceDecision(True, sealed, {}, None))

    allowed, refused = (preparation, scene) if bootstrap else (scene, preparation)
    assert probe.admit(allowed).verdict is True
    assert probe.admit(refused).reason == 'scene_preparation_scope_mismatch'
    altered = dict(vars(allowed), resources={**resources, 'source_width_px': 120})
    assert probe.admit(SimpleNamespace(**altered)).reason == 'scene_preparation_scope_mismatch'
    altered = dict(vars(allowed), owner_id='other-plan') if bootstrap else dict(vars(allowed), id='4' * 32)
    assert probe.admit(SimpleNamespace(**altered)).reason == 'scene_preparation_scope_mismatch'


def test_scene_preparation_http_shape_only_accepts_an_existing_request_identity():
    valid = {'request_id': '01234567-89ab-4cde-8fab-0123456789ab', 'kind': 'scene_window',
             'shape': {'scene_request_id': 'a' * 32}}
    assert DevicePreparationRequest.model_validate(valid).shape.scene_request_id == 'a' * 32
    for shape in ({'scene_request_id': '/tmp/source.mp4'},
                  {**valid['shape'], 'source_path': '/tmp/source.mp4'},
                  {**valid['shape'], 'max_process_rss_bytes': 0}):
        with pytest.raises(ValueError):
            DevicePreparationRequest.model_validate({**valid, 'shape': shape})
