from types import SimpleNamespace

import pytest

from app.assistant.turn_admission_use_case import (
    ReadConversationOwner,
    TurnAdmissionUseCase,
    TurnRejected,
)


class _MissingRequestContext:
    def get_turn(self, _turn_id):
        return {"conversation_id": "conversation", "status": "running"}

    def consumed_turn_request_context(self, *_args):
        return {}


def test_stop_does_not_acknowledge_without_same_member_request_context():
    conversations = _MissingRequestContext()
    operation = TurnAdmissionUseCase(conversations_for=lambda: conversations).stop(
        "conversation", "turn",
    )
    checkpoint = next(operation)
    assert isinstance(checkpoint, ReadConversationOwner)
    with pytest.raises(TurnRejected) as rejected:
        operation.send(("workspace", "member", SimpleNamespace()))
    assert rejected.value.status_code == 409
    assert "原请求回执无法核对" in str(rejected.value)
