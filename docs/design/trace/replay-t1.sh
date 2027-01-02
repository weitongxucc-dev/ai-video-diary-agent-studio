#!/bin/sh
set -eu
if [ -n "${PLAYWRIGHT_DIR:-}" ]; then
  PLAYWRIGHT_DIR=$(cd "$PLAYWRIGHT_DIR" && pwd -P)
  export PLAYWRIGHT_DIR
fi
cd "$(dirname "$0")/../prototypes/trace/T1"
node --check app.js
node check.mjs
node build.mjs --check
# Read type declarations only. No imports from the application or database access.
python3 - <<'PYTHON'
import ast
from pathlib import Path
root = Path("../../../../../apps/api/app/agent_runs")
models = {}
for name in ("contracts.py", "projection.py"):
    for node in ast.parse((root / name).read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ClassDef):
            models[node.name] = {field.target.id for field in node.body if isinstance(field, ast.AnnAssign)}
required = {
    "AgentStep": "parent_step_id kind tool_receipt_id job_id decision_request_id timeline_version_id retry_of_step_id",
    "AgentRunEvent": "occurred_at recorded_at visibility actor",
    "ToolReceipt": "invocation_id permission_scope input_summary",
    "TrajectoryProjectionResponse": "run attempts events jobs decisions timelines outputs evaluations consistency diagnostics page",
    "TrajectoryRunSummary": "run_id conversation_id creation_request_id current_timeline_version_id started_at finished_at",
    "TrajectoryStepProjection": "step_id parent_step_id sequence kind status started_at finished_at duration_ms tool job timeline children",
    "TrajectoryEventProjection": "event_id sequence occurred_at step_id references",
    "TrajectoryDecisionProjection": "request_id target_refs response required_authority",
    "TrajectoryDiagnostics": "model_request_count model_retry_count tool_call_count job_count usage_status_counts",
    "TrajectoryPage": "next_after has_more total_matching",
}
for model, names in required.items():
    missing = set(names.split()) - models[model]
    if missing:
        raise SystemExit(f"{model} 缺少映射字段 {sorted(missing)}")
print("通过 · 只读核对", len(required), "个契约及投影类型的关键字段")
PYTHON
case "${1:-}" in
  --check) exit 0 ;;
  ""|--capture) ;;
  *) echo '用法 replay-t1.sh [--check|--capture]' >&2; exit 2 ;;
esac
if [ -z "${PLAYWRIGHT_DIR:-}" ] && ! node -e 'require.resolve("playwright")' 2>/dev/null; then
  for dir in "$HOME"/.npm/_npx/*; do
    if [ -f "$dir/node_modules/playwright/package.json" ]; then
      export PLAYWRIGHT_DIR="$dir"
      break
    fi
  done
fi
node verify.mjs "$@"
