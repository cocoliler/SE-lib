"""Port for durable planning progress keyed to the immutable request."""

from __future__ import annotations

from typing import Protocol


class PlanningCheckpoint(Protocol):
    def load(self, snapshot_key: str) -> dict[str, object] | None: ...

    def save(self, snapshot_key: str, state: dict[str, object]) -> None: ...
