#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
CALLER_CWD="$PWD"
NODE_BIN="${NODE_BIN:-node}"
NPM_BIN="${NPM_BIN:-npm}"

need_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Error: missing required command: $1" >&2
    exit 1
  fi
}

help_only=0
if [ "$#" -eq 0 ] || [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  help_only=1
fi

ensure_npm_deps() {
  if [ ! -d "$ROOT_DIR/node_modules/playwright" ]; then
    echo "Installing npm dependencies..."
    if [ -f "$ROOT_DIR/package-lock.json" ]; then
      (cd "$ROOT_DIR" && "$NPM_BIN" ci)
    else
      (cd "$ROOT_DIR" && "$NPM_BIN" install)
    fi
  fi
}

ensure_playwright_browser() {
  local browser_root="${PLAYWRIGHT_BROWSERS_PATH:-$HOME/.cache/ms-playwright}"
  if [ -d "$browser_root" ] && find "$browser_root" -maxdepth 1 -type d \( -name 'chromium-*' -o -name 'chromium_headless_shell-*' \) | grep -q .; then
    return
  fi

  echo "Installing Playwright Chromium..."
  (cd "$ROOT_DIR" && "$ROOT_DIR/node_modules/.bin/playwright" install chromium)
}

ensure_local_browser_libs() {
  local need_libs=0
  if ! ldconfig -p 2>/dev/null | grep -q 'libnspr4\.so'; then
    need_libs=1
  fi
  if ! ldconfig -p 2>/dev/null | grep -q 'libnss3\.so'; then
    need_libs=1
  fi

  local libdir="$ROOT_DIR/.runtime-libs/usr/lib/x86_64-linux-gnu"
  if [ "$need_libs" -eq 1 ]; then
    if ! command -v apt-get >/dev/null 2>&1 || ! command -v dpkg-deb >/dev/null 2>&1; then
      echo "Warning: missing browser runtime libs and cannot auto-download them on this system." >&2
      return
    fi

    if [ ! -f "$libdir/libnspr4.so" ] || [ ! -f "$libdir/libnss3.so" ]; then
      echo "Downloading user-space browser runtime libraries..."
      rm -rf "$ROOT_DIR/.runtime-libs" "$ROOT_DIR/.runtime-libs-cache"
      mkdir -p "$ROOT_DIR/.runtime-libs" "$ROOT_DIR/.runtime-libs-cache"
      (
        cd "$ROOT_DIR/.runtime-libs-cache"
        apt-get download libnspr4 libnss3 >/dev/null
      )
      for deb in "$ROOT_DIR"/.runtime-libs-cache/*.deb; do
        dpkg-deb -x "$deb" "$ROOT_DIR/.runtime-libs"
      done
    fi
  fi

  if [ -d "$libdir" ]; then
    export LD_LIBRARY_PATH="$libdir${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  fi
}

need_cmd "$NODE_BIN"
need_cmd "$NPM_BIN"
if [ "$help_only" -ne 1 ]; then
  ensure_npm_deps
  ensure_playwright_browser
  ensure_local_browser_libs
fi

cd "$ROOT_DIR"
XHS_REPLAY_ROOT="$ROOT_DIR" XHS_REPLAY_CALLER_CWD="$CALLER_CWD" "$NODE_BIN" - "$@" <<'NODE'
const fs = require("fs");
const fsp = require("fs/promises");
const path = require("path");
const readline = require("readline");
const { spawn } = require("child_process");

const ROOT_DIR = process.env.XHS_REPLAY_ROOT;
const CALLER_CWD = process.env.XHS_REPLAY_CALLER_CWD || process.cwd();
let chromium;

const API_PATH = "/api/sns/v1/live/dynamic/clip_detail_web";
const DEFAULT_PROFILE_DIR = path.join(ROOT_DIR, ".xhs-profile");
const DEFAULT_OUTPUT_DIR = path.join(ROOT_DIR, "output");
const DEFAULT_TIMEOUT_MS = 15000;
const DEFAULT_ATTEMPTS = 2;

function printHelp() {
  console.log(`Usage:
  ./xhs-live-replay.sh login [options]
  ./xhs-live-replay.sh fetch <replay-url> [options]
  ./xhs-live-replay.sh download <replay-url> [options]
  ./xhs-live-replay.sh <replay-url> [options]

Commands:
  login                 Open a dedicated browser profile so you can log in once.
  fetch <replay-url>    Print the captured replay metadata and m3u8 URL.
  download <replay-url> Capture the m3u8 URL and save a bundle directory.

Options:
  --profile-dir <path>  Browser profile directory. Default: ${DEFAULT_PROFILE_DIR}
  --output-dir <path>   Parent directory for saved bundles. Default: ${DEFAULT_OUTPUT_DIR}
  --output <path>       Explicit bundle directory path for download mode
  --timeout <ms>        Per-attempt timeout. Default: ${DEFAULT_TIMEOUT_MS}
  --attempts <n>        Page load attempts. Default: ${DEFAULT_ATTEMPTS}
  --headed              Use a visible browser window
  --overwrite           Replace existing output bundle. Default behavior
  --no-overwrite        Refuse to replace an existing output bundle
  --json                Print JSON output
  -h, --help            Show this help

Examples:
  ./xhs-live-replay.sh "https://www.xiaohongshu.com/..."
  ./xhs-live-replay.sh fetch "https://www.xiaohongshu.com/..." --json
  ./xhs-live-replay.sh download "https://www.xiaohongshu.com/..." --output-dir ./downloads`);
}

function parseArgs(argv) {
  const args = [...argv];
  const positionals = [];
  const options = {
    profileDir: DEFAULT_PROFILE_DIR,
    outputDir: DEFAULT_OUTPUT_DIR,
    output: null,
    timeoutMs: DEFAULT_TIMEOUT_MS,
    attempts: DEFAULT_ATTEMPTS,
    headed: false,
    overwrite: true,
    json: false
  };

  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];
    if (arg === "--profile-dir") {
      index += 1;
      if (!args[index]) throw new Error("--profile-dir requires a value");
      options.profileDir = path.resolve(CALLER_CWD, args[index]);
    } else if (arg === "--output-dir") {
      index += 1;
      if (!args[index]) throw new Error("--output-dir requires a value");
      options.outputDir = path.resolve(CALLER_CWD, args[index]);
    } else if (arg === "--output") {
      index += 1;
      if (!args[index]) throw new Error("--output requires a value");
      options.output = path.resolve(CALLER_CWD, args[index]);
    } else if (arg === "--timeout") {
      index += 1;
      if (!args[index]) throw new Error("--timeout requires a value");
      options.timeoutMs = Number(args[index]);
    } else if (arg === "--attempts") {
      index += 1;
      if (!args[index]) throw new Error("--attempts requires a value");
      options.attempts = Number(args[index]);
    } else if (arg === "--headed") {
      options.headed = true;
    } else if (arg === "--overwrite") {
      options.overwrite = true;
    } else if (arg === "--no-overwrite") {
      options.overwrite = false;
    } else if (arg === "--json") {
      options.json = true;
    } else if (arg === "-h" || arg === "--help") {
      options.help = true;
    } else if (arg.startsWith("--")) {
      throw new Error(`Unknown option: ${arg}`);
    } else {
      positionals.push(arg);
    }
  }

  if (!Number.isFinite(options.timeoutMs) || options.timeoutMs <= 0) {
    throw new Error("--timeout must be a positive number");
  }
  if (!Number.isInteger(options.attempts) || options.attempts <= 0) {
    throw new Error("--attempts must be a positive integer");
  }

  return { positionals, options };
}

function isProbablyUrl(value) {
  try {
    const parsed = new URL(value);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

function formatTimestamp(timestamp) {
  const numeric = Number(timestamp);
  if (!Number.isFinite(numeric)) return "unknown-time";
  const date = new Date(numeric);
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  const ss = String(date.getSeconds()).padStart(2, "0");
  return `${y}-${m}-${d} ${hh}-${mm}-${ss}`;
}

function sanitizeTitle(input) {
  return String(input || "")
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, "_")
    .replace(/\s+/g, " ")
    .trim();
}

function buildReplayResult(payload, responseUrl) {
  const clipInfo = payload?.data?.clip_info;
  const hostInfo = payload?.data?.host_info;
  const videoUrl = clipInfo?.video_url;
  if (!videoUrl) return null;

  const nickname = hostInfo?.nickname || "未知主播";
  return {
    title: sanitizeTitle(`【${nickname}】${formatTimestamp(clipInfo?.room_start_time)}`),
    video_url: videoUrl,
    replay_page_url: null,
    api_url: responseUrl,
    host_nickname: nickname,
    room_start_time: clipInfo?.room_start_time ?? null
  };
}

function createDeferred() {
  let settled = false;
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = (value) => {
      if (!settled) {
        settled = true;
        res(value);
      }
    };
    reject = (error) => {
      if (!settled) {
        settled = true;
        rej(error);
      }
    };
  });
  return { promise, resolve, reject };
}

function waitForEnter(message) {
  const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
  return new Promise((resolve) => {
    rl.question(`${message}\n`, () => {
      rl.close();
      resolve();
    });
  });
}

async function launchContext(profileDir, headed) {
  if (!chromium) {
    ({ chromium } = require(path.join(ROOT_DIR, "node_modules", "playwright")));
  }
  await fsp.mkdir(profileDir, { recursive: true });
  return chromium.launchPersistentContext(profileDir, {
    headless: !headed,
    viewport: { width: 1440, height: 960 },
    args: ["--disable-blink-features=AutomationControlled"]
  });
}

async function runLogin(options) {
  const context = await launchContext(options.profileDir, true);
  try {
    const page = context.pages()[0] || (await context.newPage());
    await page.goto("https://www.xiaohongshu.com/", {
      waitUntil: "domcontentloaded",
      timeout: options.timeoutMs
    });
    console.log(`Profile dir: ${options.profileDir}`);
    console.log("Log in inside this browser window, then press Enter here.");
    await waitForEnter("Press Enter after the login state is stable.");
  } finally {
    await context.close();
  }
}

async function captureReplayData(page, replayUrl, options) {
  let activeDeferred = null;
  let lastMatchingResponse = null;

  const responseHandler = async (response) => {
    if (!response.url().includes(API_PATH)) return;
    lastMatchingResponse = response.url();
    if (!activeDeferred) return;
    try {
      const json = await response.json();
      const result = buildReplayResult(json, response.url());
      if (result) activeDeferred.resolve(result);
    } catch (error) {
      activeDeferred.reject(new Error(`Matched API response but could not parse JSON: ${error.message}`));
    }
  };

  page.on("response", responseHandler);
  try {
    for (let attempt = 1; attempt <= options.attempts; attempt += 1) {
      const deferred = createDeferred();
      activeDeferred = deferred;
      if (attempt === 1) {
        await page.goto(replayUrl, { waitUntil: "domcontentloaded", timeout: options.timeoutMs });
      } else {
        await page.reload({ waitUntil: "domcontentloaded", timeout: options.timeoutMs });
      }

      try {
        const result = await Promise.race([
          deferred.promise,
          new Promise((resolve) => setTimeout(() => resolve(null), options.timeoutMs))
        ]);
        if (result) {
          result.replay_page_url = replayUrl;
          result.capture_attempt = attempt;
          return result;
        }
      } finally {
        activeDeferred = null;
      }
    }
  } finally {
    page.off("response", responseHandler);
  }

  const suffix = lastMatchingResponse ? ` Last matched API URL: ${lastMatchingResponse}` : "";
  throw new Error(
    "Did not capture a replay response. The page may require login or a visible browser. " +
      `Try login first, then rerun with --headed.${suffix}`
  );
}

async function fetchReplayData(replayUrl, options) {
  try {
    new URL(replayUrl);
  } catch {
    throw new Error("A valid replay URL is required.");
  }

  const context = await launchContext(options.profileDir, options.headed);
  try {
    const page = context.pages()[0] || (await context.newPage());
    return await captureReplayData(page, replayUrl, options);
  } finally {
    await context.close();
  }
}

function resolveOutputPath(result, options) {
  const bundleDir = options.output || path.resolve(options.outputDir, result.title);
  return {
    bundleDir,
    videoPath: path.join(bundleDir, "video.mp4"),
    metaPath: path.join(bundleDir, "meta.json")
  };
}

async function writeMetaFile(metaPath, result, extra = {}) {
  const payload = { ...result, ...extra };
  await fsp.writeFile(metaPath, `${JSON.stringify(payload, null, 2)}\n`, "utf8");
}

async function downloadM3U8(result, options) {
  const outputPaths = resolveOutputPath(result, options);
  await fsp.mkdir(outputPaths.bundleDir, { recursive: true });
  if (!options.overwrite && fs.existsSync(outputPaths.videoPath)) {
    throw new Error(`Output file already exists: ${outputPaths.videoPath}. Use --overwrite to replace it.`);
  }

  await writeMetaFile(outputPaths.metaPath, result, { video_file: "video.mp4" });

  const ffmpegArgs = [
    "-hide_banner",
    "-loglevel",
    "warning",
    "-stats",
    options.overwrite ? "-y" : "-n",
    "-protocol_whitelist",
    "file,http,https,tcp,tls,crypto,httpproxy",
    "-i",
    result.video_url,
    "-c",
    "copy",
    "-bsf:a",
    "aac_adtstoasc",
    outputPaths.videoPath
  ];

  await new Promise((resolve, reject) => {
    const child = spawn("ffmpeg", ffmpegArgs, { stdio: ["ignore", "inherit", "inherit"] });
    child.on("error", (error) => {
      if (error.code === "ENOENT") {
        reject(new Error("ffmpeg is not installed or not in PATH."));
        return;
      }
      reject(error);
    });
    child.on("close", (code) => {
      if (code === 0) resolve();
      else reject(new Error(`ffmpeg exited with code ${code}`));
    });
  });

  await writeMetaFile(outputPaths.metaPath, result, {
    video_file: "video.mp4",
    output_path: outputPaths.videoPath
  });

  return outputPaths;
}

function printFetchResult(result, options) {
  if (options.json) {
    console.log(JSON.stringify(result, null, 2));
    return;
  }
  console.log(`Title: ${result.title}`);
  console.log(`Video URL: ${result.video_url}`);
  console.log(`Replay Page: ${result.replay_page_url}`);
  console.log(`API URL: ${result.api_url}`);
  console.log(`Profile Dir: ${options.profileDir}`);
  console.log(`Attempt: ${result.capture_attempt}`);
}

async function runFetch(replayUrl, options) {
  const result = await fetchReplayData(replayUrl, options);
  printFetchResult(result, options);
}

async function runDownload(replayUrl, options) {
  const result = await fetchReplayData(replayUrl, options);
  const outputPaths = await downloadM3U8(result, options);
  const enrichedResult = {
    ...result,
    bundle_dir: outputPaths.bundleDir,
    output_path: outputPaths.videoPath,
    meta_path: outputPaths.metaPath
  };
  if (options.json) {
    console.log(JSON.stringify(enrichedResult, null, 2));
    return;
  }
  console.log(`Saved bundle: ${outputPaths.bundleDir}`);
  console.log(`Video: ${outputPaths.videoPath}`);
  console.log(`Meta: ${outputPaths.metaPath}`);
  console.log(`Title: ${result.title}`);
  console.log(`Video URL: ${result.video_url}`);
}

async function main() {
  const { positionals, options } = parseArgs(process.argv.slice(2));
  const firstArg = positionals[0];
  const command = isProbablyUrl(firstArg) ? "download" : firstArg;

  if (options.help || !command) {
    printHelp();
    return;
  }
  if (command === "login") {
    await runLogin(options);
    return;
  }
  if (command === "fetch") {
    const replayUrl = positionals[1];
    if (!replayUrl) throw new Error("fetch requires a replay URL");
    await runFetch(replayUrl, options);
    return;
  }
  if (command === "download") {
    const replayUrl = isProbablyUrl(firstArg) ? firstArg : positionals[1];
    if (!replayUrl) throw new Error("download requires a replay URL");
    await runDownload(replayUrl, options);
    return;
  }
  throw new Error(`Unknown command: ${command}`);
}

main().catch((error) => {
  console.error(`Error: ${error.message}`);
  process.exitCode = 1;
});
NODE
