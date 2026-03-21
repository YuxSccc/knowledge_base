# Personal Knowledge Base

## Usage

```bash
./kb add "https://www.bilibili.com/video/BV1hwwRztEQ2"
./kb add "https://space.bilibili.com/1039025435"
./kb export "战国时代_姜汁汽水" --format plain
./kb export "战国时代_姜汁汽水" --format markdown
./kb export "https://space.bilibili.com/1039025435" --format plain
./kb list-up "https://space.bilibili.com/1039025435" --output exports/up_videos.txt
```

## ASR Defaults

- Default model: `turbo`
- Override for slower/higher-quality runs: `KB_ASR_MODEL=large-v3 ./kb add "<url>"`
- Default sparse markdown timestamp interval: `20s`
- Override sparse markdown interval: `KB_SPARSE_TIMESTAMP_SECONDS=30 ./kb export "<target>" --format markdown`

## Outputs

- `data/meta.sqlite`
- `data/items/<item_id>/raw/`
- `data/items/<item_id>/extracted/`
