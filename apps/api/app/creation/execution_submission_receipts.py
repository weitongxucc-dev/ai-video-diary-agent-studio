"""Persist an external request locator alongside its accepted creation job."""
from dataclasses import asdict, dataclass
import hashlib
import json
from uuid import UUID

from app.creation.contracts import TaskEvent
from app.creation_execution import CreationExecutionActor, KIND


class ExecutionRequestReplay(RuntimeError):
    """Stop a concurrent delivery before it can repeat the accepted mutation."""


class ExecutionRequestConflict(ValueError):
    pass


@dataclass(frozen=True)
class ExecutionSubmission:
    request_id: UUID
    actor: CreationExecutionActor
    task_id: str
    action: str
    inputs: dict
    timeline_version_id: str | None

    @property
    def event_id(self):
        identity = [self.actor.workspace_id, self.actor.member_id, str(self.request_id)]
        return "event_creation_execution_request_" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def find(self, repository, *, connection, check_inputs=False):
        try:
            event = repository.execution_records.get_task_event(
                self.actor.workspace_id, self.event_id, connection=connection)
        except KeyError:
            return None
        if (event.task_id != self.task_id or event.event_type != "creation_execution_request"
                or event.payload["actor"] != self.actor.identity_payload()):
            if check_inputs:
                raise ExecutionRequestConflict("原制作请求已绑定其他任务或身份")
            return None
        if check_inputs and (event.payload["action"], event.payload["inputs"]) != (self.action, self.inputs):
            raise ExecutionRequestConflict("原制作请求已绑定不同的动作或输入")
        job = repository.job_records.get_job_run(event.workspace_id, event.job_id, connection=connection)
        self._validate_job(repository, job, connection)
        if job.input_digest != event.payload["input_digest"]:
            raise ExecutionRequestConflict("原制作请求的作业输入已变化")
        waiting = repository.job_records.creation_execution_wait_row(
            job.workspace_id, self.actor.member_id, job.id, job.input_digest, connection=connection)
        return {
            "request_id": str(self.request_id), "task_id": self.task_id, "action": event.payload["action"],
            "inputs": event.payload["inputs"], "timeline_version_id": event.payload["timeline_version_id"],
            "input_digest": job.input_digest, "job": asdict(job), "device_queue_active": waiting is not None,
        }

    def _validate_job(self, repository, job, connection):
        start = repository.execution_records.get_task_event(
            job.workspace_id, f"event_{job.id}_start", connection=connection)
        if (job.workspace_id != self.actor.workspace_id or job.task_id != self.task_id or job.kind != KIND
                or CreationExecutionActor.from_event(job.workspace_id, start.payload) != self.actor
                or start.payload.get("input_digest") != job.input_digest):
            raise PermissionError("原制作作业的成员、任务或输入不可核验")

    def bind(self, repository, job, connection):
        if not connection.in_transaction:
            connection.execute("BEGIN IMMEDIATE")
        if self.find(repository, connection=connection, check_inputs=True) is not None:
            raise ExecutionRequestReplay()
        task = repository.task_records.get_creation_task(job.workspace_id, self.task_id, connection=connection)
        if task.owner_user_id != (self.actor.user_id or self.actor.member_id):
            raise PermissionError("当前成员不能为该任务登记制作请求")
        expected_version = self.inputs.get("timeline_version_id", self.timeline_version_id)
        if task.current_timeline_version_id != expected_version:
            raise ExecutionRequestConflict("制作请求的作品版本已变化")
        self._validate_job(repository, job, connection)
        if self.inputs.get("input_digest", job.input_digest) != job.input_digest:
            raise ExecutionRequestConflict("制作请求的输入摘要已变化")
        repository.execution_records.append_task_event(TaskEvent(
            self.event_id, job.workspace_id, self.task_id, job.id, "creation_execution_request",
            {"action": self.action, "actor": self.actor.identity_payload(), "inputs": self.inputs,
             "timeline_version_id": expected_version, "input_digest": job.input_digest},
        ), connection=connection)
