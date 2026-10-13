# Changelog

## 0.1.1 - 2026-10-13

### Added

- Support Bilibili season collection URLs with pagination and deduplication.
  Imports are restricted to collection members and fail without falling back
  to importing the creator's entire space.

### Fixed

- Preserve project-relative asset paths when `data/` is a symbolic link to
  storage outside the repository.
- Recover completed Tencent Meeting downloads when asset registration failed,
  reusing the video and source metadata on retry.

### Changed

- Default Codex model to `gpt-6.1-sol` with `high` reasoning effort, and update
  settings suggestions and configuration examples.

### Known limitation

- Codex CLI 0.146.1 failed to parse the newer model metadata and returned a
  model-not-supported error for `gpt-6.1-sol` with ChatGPT authentication in the
  observed deployment. Upgrade the configured Codex CLI and verify a minimal
  model call before retrying normalization. This release does not bundle or
  upgrade Codex CLI.
