"""Alembic 启动路径：空库升级后 13 张表齐备且可读写。"""

from __future__ import annotations

import sqlite3

from fastapi.testclient import TestClient

from app.main import create_app
from api_support import make_settings

EXPECTED_TABLES = {
    "projects",
    "specs",
    "spec_revisions",
    "planning_runs",
    "planning_attempts",
    "plans",
    "plan_revisions",
    "tasks",
    "task_dependencies",
    "task_details",
    "plan_derivations",
    "layouts",
    "commands",
}


def test_alembic_startup_creates_schema(tmp_path, stub_engine) -> None:
    settings = make_settings(tmp_path, use_alembic=True)
    app = create_app(settings, stub_engine)
    with TestClient(app) as client:
        assert client.app.state.schema_mode == "alembic"
        project = client.post("/api/v1/projects", json={"name": "迁移项目"}).json()
        assert project["id"]

    database_path = settings.data_dir / "flowstudio.db"
    connection = sqlite3.connect(database_path)
    try:
        names = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        revision_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(plan_revisions)")
        }
        task_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(tasks)")
        }
        run_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(planning_runs)")
        }
    finally:
        connection.close()

    assert EXPECTED_TABLES <= names
    assert "alembic_version" in names
    # 版本名称由后续迁移添加，升级到 head 后必须存在。
    assert "name" in revision_columns
    # 模块草案迁移：模块是规划作用域，任务只保存可选归属。
    assert "module_id" in task_columns
    assert {"modules_json"} <= revision_columns
    assert {"scope", "modules_json"} <= run_columns
    # P1 细化迁移：目标、草稿快照与 diff 都落在运行行内。
    assert {
        "target_module_id",
        "target_task_id",
        "base_json",
        "base_hash",
        "refine_json",
    } <= run_columns
