"""使用规划运行自己的事务保存已完成阶段及模型预算。"""

from __future__ import annotations

import json

from sqlalchemy import or_, update
from sqlalchemy.orm import Session, sessionmaker

from flowstudio_contracts import PlanningStatus
from .tables import PlanningRunRow


class SqlPlanningCheckpoint:
    def __init__(self, sessions: sessionmaker[Session], run_id: str) -> None:
        self.sessions = sessions
        self.run_id = run_id

    def load(self, snapshot_key: str) -> dict[str, object] | None:
        with self.sessions() as session:
            row = session.get(PlanningRunRow, self.run_id)
            if row is None or row.status != PlanningStatus.RUNNING.value:
                raise RuntimeError("规划运行已退出运行状态")
            if row.checkpoint_key not in (None, snapshot_key):
                raise RuntimeError("规划检查点与当前快照不一致")
            return json.loads(row.checkpoint_json) if row.checkpoint_json else None

    def save(self, snapshot_key: str, state: dict[str, object]) -> None:
        with self.sessions.begin() as session:
            result = session.execute(
                update(PlanningRunRow)
                .where(
                    PlanningRunRow.id == self.run_id,
                    PlanningRunRow.status == PlanningStatus.RUNNING.value,
                    or_(PlanningRunRow.checkpoint_key.is_(None), PlanningRunRow.checkpoint_key == snapshot_key),
                )
                .values(checkpoint_key=snapshot_key, checkpoint_json=json.dumps(state, ensure_ascii=False))
            )
            if result.rowcount != 1:
                raise RuntimeError("规划检查点已失效")
