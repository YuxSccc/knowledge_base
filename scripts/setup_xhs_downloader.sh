#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
VENDOR_DIR="$ROOT_DIR/vendors/xhs_replay_downloader"
NPM_BIN="${NPM_BIN:-npm}"

if ! command -v "$NPM_BIN" >/dev/null 2>&1; then
  echo "Error: npm is required for the XHS replay downloader." >&2
  exit 1
fi

if [ ! -f "$VENDOR_DIR/package-lock.json" ]; then
  echo "Error: missing $VENDOR_DIR/package-lock.json. The vendored downloader is incomplete." >&2
  exit 1
fi

echo "Installing XHS replay downloader npm dependencies..."
(cd "$VENDOR_DIR" && "$NPM_BIN" ci)

echo "Installing Playwright Chromium..."
(cd "$VENDOR_DIR" && "$VENDOR_DIR/node_modules/.bin/playwright" install chromium)

echo "XHS replay downloader is ready."
