"""启动恢复：把未终结的 PlanningRun 标记为 FAILED(PROCESS_INTERRUPTED)。

有检查点的运行可显式继续，并沿用累计预算。
"""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from flowstudio_contracts import PlanningStatus
from .repos import dump
from .tables import PlanningRunRow


def mark_interrupted(session: Session) -> int:
    result = session.execute(
        update(PlanningRunRow)
        .where(
            PlanningRunRow.status.in_(
                [PlanningStatus.QUEUED.value, PlanningStatus.RUNNING.value]
            )
        )
        .values(
            status=PlanningStatus.FAILED.value,
            error_json=dump(
                {
                    "code": "PROCESS_INTERRUPTED",
                    "message": "进程在规划完成前退出。已有检查点时可以继续规划。",
                }
            ),
        )
    )
    return int(result.rowcount or 0)
