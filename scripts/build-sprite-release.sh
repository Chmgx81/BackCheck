#!/usr/bin/env bash
# Build a self-contained release archive for the Fly.io Sprite.
#
# Output: dist/backcheck-sprite-release.tar.gz
# The archive contains the FastAPI app, the Next.js standalone server, and the
# service launcher. Secrets (.env) are never included.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="$ROOT/dist"
STAGE="$DIST/sprite-release"

rm -rf "$STAGE"
mkdir -p "$STAGE/frontend" "$STAGE/scripts"

cd "$ROOT/frontend"
npm run build

cd "$ROOT"
cp -R frontend/.next/standalone/. "$STAGE/frontend/"
mkdir -p "$STAGE/frontend/.next"
cp -R frontend/.next/static "$STAGE/frontend/.next/static"
cp -R frontend/public "$STAGE/frontend/public"

cp -R backend/app "$STAGE/app"
find "$STAGE/app" -name "__pycache__" -type d -prune -exec rm -rf {} +
cp -R backend/profiles "$STAGE/profiles"
cp backend/pyproject.toml backend/uv.lock backend/.python-version "$STAGE/"
cp scripts/start-sprite-app.sh "$STAGE/scripts/start-sprite-app.sh"
cp scripts/seed-public-box.py "$STAGE/scripts/seed-public-box.py"
chmod +x "$STAGE/scripts/start-sprite-app.sh" "$STAGE/scripts/seed-public-box.py"

tar -C "$STAGE" -czf "$DIST/backcheck-sprite-release.tar.gz" .
echo "Wrote $DIST/backcheck-sprite-release.tar.gz"
