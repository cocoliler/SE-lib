"""Alembic 启动路径：空库升级后 15 张表齐备且可读写。"""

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
    "workflows",
    "workflow_versions",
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
    finally:
        connection.close()

    assert EXPECTED_TABLES <= names
    assert "alembic_version" in names
    # 版本名称由后续迁移添加，升级到 head 后必须存在。
    assert "name" in revision_columns
