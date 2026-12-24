#!/bin/bash
# Build AI视频日记 Agent Studio macOS .app
# Prerequisites: node, pnpm, python3, pyinstaller, curl, tar, npm
# build:services fetches the pinned Node 22.24.0 tarball and installs Pi 1.10.0
# (scripts/bundle-runtime.js) before packaging, so the build needs network access.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DESKTOP_DIR="$SCRIPT_DIR"
echo "=== AI视频日记 Agent Studio Build ==="
echo ""

# ── Single package entry ──
echo "[1/2] Installing Electron dependencies..."
cd "$DESKTOP_DIR"
pnpm install --frozen-lockfile

echo "[2/2] Building and packaging macOS app..."
pnpm build:mac
echo ""

echo "=== Build Complete ==="
echo "Output: $DESKTOP_DIR/dist/mac/"
ls -la "$DESKTOP_DIR/dist/mac/" 2>/dev/null || echo "(check dist/ for output)"
