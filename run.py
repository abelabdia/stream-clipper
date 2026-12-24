"""Clip pipeline, version 1: VOD -> best moments -> vertical clips -> review page.

    python run.py morebilal --list            show recent VODs
    python run.py morebilal                   clip the latest VOD
    python run.py morebilal --vod 01a2714e    clip a specific VOD
    python run.py morebilal --no-render       only find moments
    python run.py morebilal --preview         render from the 160p copy (fast test)

Nothing here publishes anything. Clips land in work/<streamer>/<vod>/clips/
and review.html shows them side by side for you to check.
"""
import argparse
import html
import json
import sys
from pathlib import Path

import numpy as np

from clipper import kick, media, moments

ROOT = Path(__file__).parent


def hms(s):
    s = int(s)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def write_review(work, vod, ms, cfg):
    rows = []
    for m in ms:
        clip = f"clips/{m['rank']:02d}_{hms(m['start_s']).replace(':', '-')}.mp4"
        chat = "<br>".join(html.escape(t) for t in m["chat_sample"])
        has = (work / clip).exists()
        player = (f'<video src="{clip}" controls preload="metadata"></video>' if has
                  else f'<img src="thumbs/{m["rank"]:02d}.jpg">')
        rows.append(f"""
<div class="card">
  {player}
  <div class="info">
    <h2>#{m['rank']} &middot; {hms(m['start_s'])} &ndash; {hms(m['end_s'])}</h2>
    <p>Score {m['score']} &middot; chat {m['chat_x_normal']}&times; normal &middot; loudness {m['loud_z']}</p>
    <p class="file">{clip}</p>
    <details><summary>Chat at the peak ({len(m['chat_sample'])} msgs)</summary><p class="chat">{chat}</p></details>
  </div>
</div>""")
    warn = "" if cfg["permission"]["granted"] else (
        '<p class="warn">No permission recorded from this streamer yet: review only, do not publish.</p>')
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>Review: {html.escape(cfg['slug'])} {hms(vod['duration'])}</title>
<style>
body{{font-family:Segoe UI,Arial,sans-serif;background:#111;color:#eee;margin:24px}}
h1{{font-size:20px}} .warn{{background:#5a1d1d;padding:10px 14px;border-radius:6px}}
.grid{{display:flex;flex-wrap:wrap;gap:18px}}
.card{{background:#1c1c1c;border-radius:8px;padding:12px;width:300px}}
video,img{{width:100%;border-radius:6px;background:#000}}
h2{{font-size:15px;margin:8px 0 4px}} p{{font-size:13px;margin:4px 0;color:#bbb}}
.file{{font-family:Consolas,monospace;font-size:11px;color:#888}}
.chat{{max-height:220px;overflow:auto;font-size:12px;color:#ccc}}
</style></head><body>
<h1>{html.escape(cfg['slug'])} &middot; {html.escape(vod['title'])} &middot; {vod['start_time'][:10]} &middot; {hms(vod['duration'])}</h1>
<p><a style="color:#53fc18" href="{vod['url']}">{vod['url']}</a></p>
{warn}
<div class="grid">{''.join(rows)}</div>
</body></html>"""
    (work / "review.html").write_text(page, encoding="utf-8")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("streamer")
    ap.add_argument("--vod", help="VOD id (or its first characters); default: latest")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--count", type=int)
    ap.add_argument("--layout", choices=["blur", "crop"])
    ap.add_argument("--no-render", action="store_true")
    ap.add_argument("--preview", action="store_true", help="render from the 160p copy")
    a = ap.parse_args()

    cfg = json.loads((ROOT / "streamers" / f"{a.streamer}.json").read_text(encoding="utf-8"))
    if a.count:
        cfg["clip"]["count"] = a.count
    if a.layout:
        cfg["clip"]["layout"] = a.layout
    cid = cfg["channel_id"]

    if a.list:
        for v in kick.list_vods(cid):
            print(f"{v['id'][:8]}  {v['start_time'][:16]}  {hms(v['duration'])}  {v['title']}")
        return

    vod = kick.get_vod(cid, a.vod) if a.vod else kick.list_vods(cid)[0]
    work = ROOT / "work" / cfg["slug"] / f"{vod['start_time'][:10]}_{vod['id'][:8]}"
    (work / "clips").mkdir(parents=True, exist_ok=True)
    (work / "thumbs").mkdir(exist_ok=True)
    (work / "vod.json").write_text(json.dumps(vod, indent=2), encoding="utf-8")
    print(f"VOD {vod['id'][:8]}  {vod['title']}  {hms(vod['duration'])}")

    print("1/4 chat replay")
    kick.download_chat(cid, vod, work / "chat.jsonl")
    chat = moments.load_chat(work / "chat.jsonl")

    print("2/4 low-res copy + loudness")
    low = work / "low_160p.mp4"
    media.download_lowres(vod["url"], low)
    loud_path = work / "loudness.npy"
    if loud_path.exists():
        loud = np.load(loud_path)
    else:
        loud = media.loudness_per_second(low)
        np.save(loud_path, loud)

    bright_path = work / "brightness.npy"
    if bright_path.exists():
        bright = np.load(bright_path)
    else:
        bright = media.brightness_per_second(low)
        np.save(bright_path, bright)

    print("3/4 finding moments")
    ms = moments.find_moments(chat, loud, vod["duration"], cfg, bright)
    (work / "moments.json").write_text(json.dumps(ms, indent=2, ensure_ascii=False), encoding="utf-8")
    for m in ms:
        print(f"  #{m['rank']}  {hms(m['start_s'])}  score {m['score']}  chat {m['chat_x_normal']}x")
        media.thumbnail(low, m["peak_s"] - 5, work / "thumbs" / f"{m['rank']:02d}.jpg")

    if not a.no_render:
        print("4/4 rendering vertical clips")
        src = low if a.preview else media.stream_url(vod["url"])
        for m in ms:
            out = work / "clips" / f"{m['rank']:02d}_{hms(m['start_s']).replace(':', '-')}.mp4"
            if out.exists():
                continue
            print(f"  clip #{m['rank']} ...")
            media.render_clip(src, m["start_s"], m["end_s"] - m["start_s"], out, cfg["clip"]["layout"])

    write_review(work, vod, ms, cfg)
    print(f"\nDone. Review page: {work / 'review.html'}")


if __name__ == "__main__":
    sys.exit(main())
