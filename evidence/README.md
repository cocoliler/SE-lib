# Acceptance Evidence

`scripts/verify_all.ps1` writes each run to `evidence/runs/<timestamp>/`.
Generated runs are local and ignored by Git.

P6 完整案例验收另有两份固定产物：

- `p6-acceptance.json`：`backend/scripts/p6_acceptance.py` 的逐步执行记录
  （命令、状态码、耗时、关键事实与总计）。
- `p6-migration-backup.db`：迁移回退演练前的 SQLite 备份。

Each run contains:

- `summary.md`: human-readable status and command results
- `summary.json`: machine-readable execution record
- `logs/`: raw command, backend and browser logs
- `runtime/`: isolated SQLite data used by the HTTP test
- `browser-*.png`: specification, workflow and dark-theme UI evidence
- `p0-state.json`: IDs and hashes used to verify restart persistence
- `real-acceptance*.json`: REAL run, usage, timing, proposal and review evidence
- `quality-python.json`: Q02 orchestration and Q03 persistence measurements
- `quality-browser.json`: Q04 canvas and Q08 accessibility measurements

Do not place API keys, `.env` files, user documents or downloaded evidence in this directory.
The summary intentionally records TEST-only execution; REAL acceptance must be recorded
separately with its model, prompt version, usage and human review.
