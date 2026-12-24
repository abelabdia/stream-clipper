# Changelog

## 1.0.1 (2026-12-24)

### Fixed
- **Live recording saved nothing on Kick streams.** After pressing "Start recording", the recorder showed it was running but never saved any video, so "Clip last N min" had nothing to clip. ffmpeg's reconnect option made it re-read Kick's live playlist forever without downloading the video. The option is removed, and the app already starts ffmpeg again on its own if the stream drops.
- **A stuck recording now recovers by itself.** If no new video is saved for 40 seconds, the app restarts the recording with a fresh stream link and shows "stream stalled, reconnecting…" instead of staying silent.

## 1.0.0 (2026-12-24)

First release.
