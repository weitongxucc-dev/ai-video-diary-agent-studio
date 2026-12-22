"""HTTP adapter for the device preparation application."""
from fastapi import APIRouter, HTTPException, Request

from app.device_preparation_application import DevicePreparationConflict
from app.device_resource_profile import DeviceProfileUnavailable
from app.device_scheduler import RecoveryBlocked
from app.montage_resource_preparation import MontagePreparationNotApplicable
from app.schemas import DevicePreparationRequest


def _respond(action):
    try:
        return action()
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, '设备准备请求不存在') from exc
    except MontagePreparationNotApplicable as exc:
        raise HTTPException(409, exc.detail) from exc
    except (DeviceProfileUnavailable, DevicePreparationConflict, ValueError, RecoveryBlocked) as exc:
        raise HTTPException(409, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


def build_device_preparation_router(*, authorized_actor, application, profile_status, actor_scope, saved_profile_summary=None):
    router = APIRouter(prefix='/api/device/resource-preparations')

    def bound_actor(request):
        actor = authorized_actor(request)
        expected = request.headers.get('X-Device-Preparation-Scope')
        if expected is not None and expected != actor_scope(actor):
            raise HTTPException(409, '当前设备或成员身份已变化，请重新读取准备状态。')
        return actor

    @router.get('')
    def current_profile(request: Request):
        return profile_status(authorized_actor(request))

    if saved_profile_summary is not None:
        @router.get('/profile/summary')
        def saved_profile(request: Request):
            authorized_actor(request)
            return saved_profile_summary()

    @router.post('')
    def prepare(payload: DevicePreparationRequest, request: Request):
        actor = bound_actor(request)
        return _respond(lambda: application(kind=payload.kind).dispatch('prepare',
            shape=payload.shape.model_dump(), request_id=str(payload.request_id), actor=actor))

    @router.get('/{request_id}')
    def status(request_id: str, request: Request):
        actor = bound_actor(request)
        return _respond(lambda: application(request_id=request_id, actor=actor).status(request_id, actor))

    @router.post('/{request_id}/finalize')
    def finalize(request_id: str, request: Request):
        actor = bound_actor(request)
        return _respond(lambda: application(request_id=request_id, actor=actor).finalize(request_id, actor))

    return router
