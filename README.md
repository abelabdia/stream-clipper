# Stream Clipper

A Windows app for turning streams into vertical clips for TikTok, YouTube Shorts, Instagram Reels and Facebook Reels.

1. **Find & Clip**: type a streamer's name (Kick, Twitch or YouTube) or paste a YouTube link. Play a past stream, pick the start and end, or let the app find the best moments from chat activity (Kick) or YouTube's "most replayed" data. You can also watch a live stream and clip the last 1–30 minutes.
2. **Layout**: turn the clip into 1080×1920, with a blurred background, a full-screen crop, or the streamer's camera on top and the gameplay below.
3. **Publish**: open the upload pages of the accounts you choose, each in its own browser profile, with the caption copied and the video file ready to drag in. Nothing is posted automatically.

> Only publish clips of streamers who gave you permission. The app keeps publishing locked until you tick that box for the streamer.

## Install (for users)

Download the zip from [Releases](../../releases), unzip it, and double-click `Install.cmd`. No administrator rights are needed. See `packaging/README.txt`.

## Run from source

Needs Windows 10/11, Python 3.9+, [ffmpeg](https://ffmpeg.org) and [yt-dlp](https://github.com/yt-dlp/yt-dlp) on PATH, and Microsoft Edge WebView2.

```powershell
py -3.9 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pythonw -m app.main
```

## Build the installer zip

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

This writes `dist\StreamClipper-<version>-windows.zip`, with ffmpeg and yt-dlp copied in from your PC.

## Layout of the code

- `app/core.py`: everything the app does (channels, clips, live recorder, layouts, accounts, updates)
- `app/server.py`: local web server for the window (localhost only)
- `app/static/`: the interface (HTML/CSS/JS, plus [hls.js](https://github.com/video-dev/hls.js), Apache-2.0)
- `clipper/`: Kick API, chat replay, moment scoring, ffmpeg helpers; `run.py` is an older command-line version
- `packaging/`: installer, uninstaller and build script

Privacy: accounts, settings and browser logins are kept on your PC only (`data/`, `profiles/`, or `%LOCALAPPDATA%\StreamClipper` when installed) and are excluded from git.
