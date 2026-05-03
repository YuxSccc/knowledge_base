# XHS Replay Downloader

用于下载小红书直播回放分享链接。

支持的链接类型示例：

```text
https://www.xiaohongshu.com/fe/live-h5/page/live_replay/...
```

## 依赖

- Node.js `>= 18`
- `npm`
- `ffmpeg`

依赖版本由 `package-lock.json` 固定。首次使用前建议在项目根目录执行：

```bash
bash scripts/setup_xhs_downloader.sh
```

也可以在本目录手动执行：

```bash
npm ci
npx playwright install chromium
```

## 快速开始

直接下载一个小红书直播回放分享链接：

```bash
bash xhs-live-replay.sh "https://www.xiaohongshu.com/fe/live-h5/page/live_replay/..."
```

## 常用命令

下载到默认目录：

```bash
bash xhs-live-replay.sh "https://www.xiaohongshu.com/fe/live-h5/page/live_replay/..."
```

指定输出目录：

```bash
bash xhs-live-replay.sh "https://www.xiaohongshu.com/fe/live-h5/page/live_replay/..." --output-dir ./downloads
```

指定输出 bundle 目录：

```bash
bash xhs-live-replay.sh download "https://www.xiaohongshu.com/fe/live-h5/page/live_replay/..." --output ./downloads/my-replay
```

只抓取信息，不下载：

```bash
bash xhs-live-replay.sh fetch "https://www.xiaohongshu.com/fe/live-h5/page/live_replay/..." --json
```

如果页面需要登录：

```bash
bash xhs-live-replay.sh login
```

之后再执行下载命令即可。

如果页面只在可见浏览器窗口中触发加载：

```bash
bash xhs-live-replay.sh "https://www.xiaohongshu.com/fe/live-h5/page/live_replay/..." --headed
```
