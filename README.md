# Google Recorder intervals

Index recordings available to your authorized Google Recorder account. Search by time range, verify media and transcript boundaries, and export excerpts locally with FFmpeg. The SQLite index, original audio, transcripts and output manifests are stored outside Git.

## Install and use

Use Linux with Python 3.11 or newer, FFmpeg and FFprobe. Tkinter is needed for the optional desktop interface. Run `python3 -m recorder --help` from the checkout. The `bin/recorder` launcher can be linked into your local PATH.

Set `RECORDER_BROWSE_COMMAND` to the absolute path of a compatible local browser adapter and `RECORDER_BROWSER_PROFILE` to a dedicated profile with your authorized Google Recorder session. The adapter provides `tabs --json` and `execute --tab` with Playwright-style JavaScript execution. It opens a temporary tab restricted to Google Recorder origins. Set `RECORDER_DOWNLOAD_DIR` if downloads go to a directory other than the desktop’s default.

```sh
python3 -m recorder sync --full
python3 -m recorder status
python3 -m recorder gui
```

Use `--db` before the command to select a private index. The systemd user unit shown in `systemd/` expects a launcher under `~/.local/bin` and local browser settings in `~/.config/recorder/browser.env`. The browser session and live sync require local setup.

GitHub Actions runs fixture tests for pagination, recovery, dates and transcript boundaries, and checks extraction with an FFmpeg-generated test signal.
