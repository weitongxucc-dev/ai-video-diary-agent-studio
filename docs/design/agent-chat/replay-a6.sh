#!/bin/sh
# Keep the review snapshot and the application's dependencies untouched.
set -eu
R=$(cd "$(dirname "$0")/../../.." && pwd -P)
src="$R/docs/design/prototypes/agent-chat/A6"
if [ "${1:-}" != "--check" ]; then
  : "${PLAYWRIGHT_DIR:?请指定装有 Playwright 的目录，见 acceptance.md}"
  S=$(cd "$PLAYWRIGHT_DIR" && pwd -P)
fi
cd "$src"
python3 - <<'PY'
from pathlib import Path
import hashlib
lines = Path('SHA256SUMS').read_text().splitlines()
for line in lines:
    digest, name = line.split('  ', 1)
    if hashlib.sha256(Path(name).read_bytes()).hexdigest() != digest:
        raise SystemExit('文件内容变化 ' + name)
print('A6 原件校验通过', len(lines))
PY
if [ "${1:-}" = "--check" ]; then exit 0; fi
A=$(mktemp -d "${TMPDIR:-/tmp}/yaohe-a6.XXXXXXXX")
export R S A
unset OUT
echo "本次复测目录 $A"
cp -R assets *.jsx scenarios.js *.mjs style.css package.json package-lock.json build.sh licenses.py "$A/"
cd "$A"
npm ci --ignore-scripts --no-audit --no-fund
S="$R" sh build.sh
cd "$S"
for test in review refs-test rail-test controls-test fit verify sheet; do
  echo "▶ $test"
  node --input-type=module < "$A/$test.mjs" > "$A/$test.txt" 2>&1 || {
    cat "$A/$test.txt"
    exit 1
  }
  cat "$A/$test.txt"
done
