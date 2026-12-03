"""细化运行的输入基底：目标、当前草稿与锁定任务。

放在 PM 包内，让提示词、解析与应用层共用同一个只读快照，避免各自复制字段。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from flowstudio_contracts import ModuleContract, Task, sha256_hex


@dataclass(frozen=True)
class RefineBase:
    """一次细化提交的草稿基底；由服务端在入队前校验并保存。"""

    modules: list[ModuleContract]
    tasks: list[Task]
    locked_task_ids: list[str] = field(default_factory=list)
    module_id: str | None = None
    task_id: str | None = None
    instructions: str | None = None

    @property
    def base_hash(self) -> str:
        return sha256_hex(
            {
                "modules": [item.model_dump(mode="json", by_alias=True) for item in self.modules],
                "tasks": [item.model_dump(mode="json", by_alias=True) for item in self.tasks],
                "locked_task_ids": sorted(self.locked_task_ids),
            }
        )

    @property
    def target_module(self) -> ModuleContract | None:
        return next(
            (item for item in self.modules if item.module_id == self.module_id), None
        )

    @property
    def target_task(self) -> Task | None:
        return next((item for item in self.tasks if item.task_id == self.task_id), None)

    def to_payload(self) -> dict[str, object]:
        """持久化用的纯数据快照；恢复时仍走契约模型重新校验。"""
        return {
            "modules": [item.model_dump(mode="json", by_alias=True) for item in self.modules],
            "tasks": [item.model_dump(mode="json", by_alias=True) for item in self.tasks],
            "locked_task_ids": list(self.locked_task_ids),
            "instructions": self.instructions,
        }

    @classmethod
    def from_payload(
        cls,
        payload: dict[str, object],
        *,
        module_id: str | None,
        task_id: str | None,
    ) -> "RefineBase":
        return cls(
            modules=[ModuleContract.model_validate(item) for item in payload.get("modules", [])],
            tasks=[Task.model_validate(item) for item in payload.get("tasks", [])],
            locked_task_ids=list(payload.get("locked_task_ids", [])),
            module_id=module_id,
            task_id=task_id,
            instructions=payload.get("instructions"),  # type: ignore[arg-type]
        )


__all__ = ["RefineBase"]
