# Korteks

**Korteks** is a lightweight, native macOS voice-driven AI coding workspace & live neural memory visualizer built on top of **Antigravity ACP (`agy`)**.

Zero Electron bloat (~86 KB native Swift + `WKWebView` binary), zero Python pip dependencies, Apple-inspired frosted glass UI, and 10 curated themes.

## Key Features

- **3D Neural Constellation Graph:** Smooth, rigid-body rotating visualization of your rules, skills, memory, active projects, and dynamic `.git` repositories (auto-added and auto-removed every 1.2s).
- **Voice-First Command Dock:** Native macOS `Speech` (`tr-TR` / `en-US`) recognition with **1.6s silence auto-send**, live waveform ring, and `AVSpeechSynthesizer` voice feedback (with instant barge-in).
- **Interactive Antigravity Permissions (`agy acp`):** Bidirectional Agent Client Protocol (ACP) client displaying real approval cards (*Allow Once / Always Allow / Reject*) directly inside the UI before running commands or modifying files.
- **Persistent Single-Session Memory:** Continuous multi-turn context across messages until you click **Yeni Oturum**, plus a full **Geçmiş** drawer (`Jarvis` archive + `Antigravity` CLI conversations with confirm-to-delete).
- **Lite XL-Style Code Editor (`Kod`):** Collapsible folder/file tree, line-numbered editor, `Tab` = 2 spaces, `Cmd+S` save, strictly sandboxed to the active project folder.
- **Read-Only Live AI Diff Viewer (`Canlı`):** Automatically opens whenever AI writes or edits a file, displaying line numbers and green `+` / red `-` highlights in real time.
- **10 Themes & Configurable Startup Window:** `Obsidian`, `Titanium`, `Phosphor`, `Paper`, `Midnight`, `Graphite`, `Nord`, `Solarized`, `Rosewood`, `Sand`, plus custom color pickers and persistent square/custom startup dimensions.

## Requirements

- macOS 12+ (Apple Silicon recommended)
- Xcode Command Line Tools (`swiftc`)
- Python 3.9+ (system Python works — zero external packages)
- Antigravity CLI (`agy`) installed at `~/.local/bin/agy` and signed in

## Quick Start

```bash
git clone https://github.com/gok24code/korteks-app.git
cd korteks-app
bash native/build_app.sh
open "native/Jarvis Brain.app"
```

## Privacy & Security

- Local-only HTTP + SSE server bound strictly to `127.0.0.1:8765`.
- Filesystem paths are redacted from `/api/graph`, responses, and TTS output.
- Code editor enforces strict `relative_to(project_root)` path-traversal protection.
- Personal runtime files (`state.json`, `conversations.json`, `backups/`) are excluded via `.gitignore`.

## License

MIT
