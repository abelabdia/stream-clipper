"""Everything the app does, without the UI: channels, VODs, cutting, live buffer,
vertical layouts, accounts and updates.  The HTTP server in server.py calls these."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urljoin

CODE = Path(__file__).resolve().parent.parent
FROZEN = getattr(sys, "frozen", False)   # running as the installed program, not from source
if FROZEN:
    # Settings, accounts and logins live in the user's AppData, so updating the app keeps them.
    # STREAMCLIPPER_HOME can point somewhere else (a portable copy, or testing).
    home = os.environ.get("STREAMCLIPPER_HOME")
    ROOT = Path(home) if home else Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "StreamClipper"
    DEFAULT_LIB = ROOT / "videos" if home else Path.home() / "Videos" / "Stream Clipper"
    # ffmpeg and yt-dlp ship next to the program.
    os.environ["PATH"] = str(Path(sys.executable).parent / "bin") + os.pathsep + os.environ.get("PATH", "")
else:
    ROOT = CODE
    DEFAULT_LIB = ROOT / "library"
ROOT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(CODE))
from clipper import kick as kickapi, moments as momentsmod  # noqa: E402
from clipper.media import video_encoder  # noqa: E402

APP_VERSION = "1.0.1"
DATA = ROOT / "data"
PROFILES = ROOT / "profiles"
CONFIG = DATA / "config.json"
# Sub-folders of the video folder. "live" is the 30-minute recording buffer.
LIB_SUBDIRS = ("raw", "final", "buffers", "frames", "thumbs", "live", "sources")
for d in (DATA / "streamers", PROFILES):
    d.mkdir(parents=True, exist_ok=True)


def load_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def _use_library(path):
    """Point every video path at `path`. Functions read these globals at call time."""
    global LIB, RAW, FINAL, BUFFERS, FRAMES, THUMBS, LIVE, SOURCES
    LIB = Path(path)
    RAW, FINAL, BUFFERS, FRAMES, THUMBS, LIVE, SOURCES = (LIB / d for d in LIB_SUBDIRS)
    for d in (RAW, FINAL, BUFFERS, FRAMES, THUMBS, LIVE, SOURCES):
        d.mkdir(parents=True, exist_ok=True)


try:
    _use_library(load_config().get("library") or DEFAULT_LIB)
except OSError:  # saved folder gone (e.g. unplugged drive): fall back to the default
    _use_library(DEFAULT_LIB)

NOWIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
PLATFORMS = ("kick", "twitch", "youtube")


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", creationflags=NOWIN, **kw)


def _slug(name):
    name = name.strip().lstrip("@")
    m = re.search(r"(?:kick\.com|twitch\.tv|youtube\.com/@?)/?([^/?#]+)", name)
    return (m.group(1) if m else name).strip().lower() if name else ""


# ----------------------------------------------------------------- jobs
JOBS = {}


def start_job(kind, fn, *args):
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "kind": kind, "status": "running", "progress": 0.0,
           "message": "", "result": None}
    JOBS[jid] = job

    def wrap():
        try:
            job["result"] = fn(job, *args)
            job["status"] = "done"
            job["progress"] = 1.0
        except Exception as e:  # shown in the UI
            job["status"] = "error"
            job["message"] = str(e)[:500]
    threading.Thread(target=wrap, daemon=True).start()
    return job


def ffmpeg_progress(job, cmd, duration, label=""):
    """Run ffmpeg, updating job['progress'] from its -progress output."""
    cmd = cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         encoding="utf-8", errors="replace", creationflags=NOWIN)
    err = []
    threading.Thread(target=lambda: err.extend(p.stderr), daemon=True).start()
    for line in p.stdout:
        if line.startswith("out_time_us=") and duration:
            try:
                t = int(line.split("=")[1]) / 1e6
                job["progress"] = max(0.0, min(0.99, t / duration))
                job["message"] = f"{label} {int(t)}s / {int(duration)}s"
            except ValueError:
                pass
    p.wait()
    if p.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + "".join(err[-5:])[-400:])


# ----------------------------------------------------------------- streamer settings
def streamer_key(platform, slug):
    return f"{platform}_{slug}"


DEFAULT_BOXES = {
    "cam": {"x": 0.0, "y": 0.0, "w": 0.3, "h": 0.33},
    "game": {"x": 0.2, "y": 0.0, "w": 0.6, "h": 1.0},
}


def get_settings(platform, slug):
    p = DATA / "streamers" / f"{streamer_key(platform, slug)}.json"
    s = {"platform": platform, "slug": slug, "permission": False,
         "layout": "blur", "boxes": json.loads(json.dumps(DEFAULT_BOXES))}
    if p.exists():
        s.update(json.loads(p.read_text(encoding="utf-8")))
    return s


def save_settings(platform, slug, changes):
    s = get_settings(platform, slug)
    s.update({k: v for k, v in changes.items() if k in ("permission", "layout", "boxes", "channel_id", "moment_count")})
    p = DATA / "streamers" / f"{streamer_key(platform, slug)}.json"
    p.write_text(json.dumps(s, indent=2), encoding="utf-8")
    return s


# ----------------------------------------------------------------- channels and VODs
def _ytdlp_json(url, flat=True, limit=20):
    cmd = ["yt-dlp", "--no-update", "-J", "--playlist-end", str(limit)]
    if flat:
        cmd.insert(3, "--flat-playlist")
    r = _run(cmd + [url], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "yt-dlp failed")
    return json.loads(r.stdout)


YT_VIDEO = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|live/|shorts/|embed/)|youtu\.be/)([A-Za-z0-9_-]{11})")


def youtube_video(url):
    """One YouTube video from its link: details, its channel, and its "most replayed" data."""
    m = YT_VIDEO.search(url)
    if not m:
        raise ValueError("That doesn't look like a YouTube video link")
    vid = m.group(1)
    r = _run(["yt-dlp", "--no-update", "-J", "--no-playlist", "--skip-download",
              f"https://www.youtube.com/watch?v={vid}"], timeout=120)
    if r.returncode != 0:
        raise ValueError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "Video not found")
    d = json.loads(r.stdout)
    work = ROOT / "work" / "youtube" / vid
    work.mkdir(parents=True, exist_ok=True)
    (work / "heatmap.json").write_text(json.dumps(d.get("heatmap") or []), encoding="utf-8")
    handle = (d.get("uploader_id") or "").lstrip("@")
    handle = handle.lower() if handle and not handle.startswith("UC") else (d.get("channel_id") or vid)
    date = d.get("upload_date") or ""
    return {"id": vid, "title": d.get("title") or "", "duration": d.get("duration") or 0,
            "date": f"{date[:4]}-{date[4:6]}-{date[6:]}" if len(date) == 8 else date,
            "thumb": d.get("thumbnail"), "url": f"https://www.youtube.com/watch?v={vid}",
            "is_live": bool(d.get("is_live")), "has_replays": bool(d.get("heatmap")),
            "channel_slug": handle, "channel_name": d.get("channel") or d.get("uploader") or handle,
            "followers": d.get("channel_follower_count"), "views": d.get("view_count")}


def channel(platform, name):
    if platform == "youtube" and YT_VIDEO.search(name or ""):
        v = youtube_video(name)
        slug = v["channel_slug"]
        live = {"title": v["title"], "viewers": None} if v["is_live"] else None
        return {"platform": "youtube", "slug": slug, "name": v["channel_name"], "avatar": None,
                "followers": v["followers"], "live": live,
                "embed": f"https://www.youtube.com/embed/{v['id']}?autoplay=1" if live else None,
                "live_url": v["url"], "chat_moments": False, "replay_moments": True,
                "video": None if live else v, "settings": get_settings("youtube", slug)}
    slug = _slug(name)
    if not slug:
        raise ValueError("Type a streamer name")
    if platform == "kick":
        r = kickapi.session().get(f"https://kick.com/api/v2/channels/{slug}", timeout=30)
        if r.status_code == 404:
            raise ValueError(f"No Kick channel called '{slug}'")
        r.raise_for_status()
        c = r.json()
        ls = c.get("livestream")
        save_settings("kick", slug, {"channel_id": c["id"]})
        return {"platform": "kick", "slug": slug, "name": (c.get("user") or {}).get("username", slug),
                "avatar": (c.get("user") or {}).get("profile_pic"),
                "followers": c.get("followers_count"),
                "live": {"title": ls.get("session_title"), "viewers": ls.get("viewer_count")} if ls else None,
                "embed": f"https://player.kick.com/{slug}",
                "live_url": f"https://kick.com/{slug}",
                "chat_moments": True,
                "settings": get_settings("kick", slug)}
    if platform == "twitch":
        live = None
        r = _run(["yt-dlp", "--no-update", "-J", f"https://www.twitch.tv/{slug}"], timeout=60)
        if r.returncode == 0:
            d = json.loads(r.stdout)
            live = {"title": d.get("description") or d.get("title"), "viewers": d.get("concurrent_view_count")}
        return {"platform": "twitch", "slug": slug, "name": slug, "avatar": None, "followers": None,
                "live": live,
                "embed": f"https://player.twitch.tv/?channel={slug}&parent=localhost&muted=false",
                "live_url": f"https://www.twitch.tv/{slug}", "chat_moments": False,
                "settings": get_settings("twitch", slug)}
    if platform == "youtube":
        live, embed = None, None
        r = _run(["yt-dlp", "--no-update", "-J", "--no-playlist", f"https://www.youtube.com/@{slug}/live"], timeout=60)
        if r.returncode == 0:
            d = json.loads(r.stdout)
            if d.get("is_live"):
                live = {"title": d.get("title"), "viewers": d.get("concurrent_view_count")}
                embed = f"https://www.youtube.com/embed/{d['id']}?autoplay=1"
        return {"platform": "youtube", "slug": slug, "name": slug, "avatar": None, "followers": None,
                "live": live, "embed": embed,
                "live_url": f"https://www.youtube.com/@{slug}/live", "chat_moments": False,
                "replay_moments": True, "settings": get_settings("youtube", slug)}
    raise ValueError("Unknown platform")


def vods(platform, name):
    slug = _slug(name)
    if platform == "kick":
        cid = get_settings("kick", slug).get("channel_id") or channel("kick", slug)["settings"]["channel_id"]
        data = kickapi._get(f"https://web.kick.com/api/v1/channels/{cid}/videos")["data"]
        out = []
        for v in data:
            page = f"https://kick.com/{slug}/videos/{v['id']}"
            t = int((v.get("duration") or 600) * 0.4)
            out.append({"id": v["id"], "title": v.get("title") or "", "date": v["start_time"][:10],
                        "start_time": v["start_time"], "end_time": v.get("end_time"),
                        "duration": v.get("duration") or 0,
                        # Kick's own per-VOD thumbnails are gone: the app grabs one frame itself.
                        "thumb": f"/api/vodthumb?id={v['id']}&t={t}&url={quote(page, safe='')}",
                        "url": page})
        return out
    if platform == "twitch":
        d = _ytdlp_json(f"https://www.twitch.tv/{slug}/videos?filter=archives&sort=time")
    else:
        # Past live streams first; channels that don't stream get their normal videos.
        raw = name.strip()
        base = (f"https://www.youtube.com/channel/{raw}" if re.fullmatch(r"UC[\w-]{22}", raw)
                else f"https://www.youtube.com/@{slug}")
        try:
            d = _ytdlp_json(base + "/streams")
        except RuntimeError:
            d = {}
        if not d.get("entries"):
            d = _ytdlp_json(base + "/videos")
    out = []
    for e in d.get("entries") or []:
        thumbs = e.get("thumbnails") or []
        out.append({"id": e.get("id"), "title": e.get("title") or "",
                    "date": (e.get("upload_date") or "")[:8], "duration": e.get("duration") or 0,
                    "thumb": thumbs[-1]["url"] if thumbs else None,
                    "url": e.get("url") or e.get("webpage_url")})
    return out


_thumb_lock = threading.Semaphore(3)


def vod_thumb(vid, t, page_url):
    """One small frame from a VOD, grabbed from its lowest quality stream and cached."""
    out = THUMBS / f"{re.sub(r'[^A-Za-z0-9_-]', '', vid)}.jpg"
    if not out.exists():
        with _thumb_lock:
            if not out.exists():
                url = stream_urls(page_url, "160p/360p/worst")[0]
                _run(["ffmpeg", "-y", "-v", "error", "-ss", str(int(t)), "-i", url,
                      "-frames:v", "1", "-vf", "scale=240:-2", str(out)], timeout=60)
    return out


def stream_urls(page_url, quality="720p60/720p/best[height<=720]/best"):
    """Direct media URL(s) for a VOD or live page. YouTube can return video + audio."""
    r = _run(["yt-dlp", "--no-update", "-g", "-f", quality, page_url], timeout=120)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "no stream found")
    return r.stdout.strip().splitlines()


_YT_PLAY = {}   # video id -> {"v": format, "a": format, "t": fetched at}


def _yt_play_formats(vid):
    """HLS video (up to 720p, H.264 preferred) and original sound for the in-app player.
    YouTube's links last a few hours; refetch after one."""
    c = _YT_PLAY.get(vid)
    if c and time.time() - c["t"] < 3600:
        return c
    r = _run(["yt-dlp", "--no-update", "-j", "--no-playlist", f"https://www.youtube.com/watch?v={vid}"], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "video not found")
    info = json.loads(r.stdout)
    _, a = _yt_hls_formats(info)
    vids = [f for f in info.get("formats") or [] if "m3u8" in (f.get("protocol") or "")
            and f.get("vcodec") not in (None, "none") and 0 < (f.get("height") or 0) <= 720]
    if not vids or not a:
        raise RuntimeError("YouTube offers no playable version of this video")
    v = max(vids, key=lambda f: ((f.get("vcodec") or "").startswith("avc1"), f.get("height") or 0, f.get("tbr") or 0))
    c = _YT_PLAY[vid] = {"v": v, "a": a, "t": time.time()}
    return c


def yt_master(vid):
    """A small HLS master playlist the player loads; it points at our own copies below."""
    c = _yt_play_formats(vid)
    v, a = c["v"], c["a"]
    codecs = ",".join(x for x in (v.get("vcodec"), a.get("acodec")) if x and x != "none")
    bw = int(((v.get("tbr") or 2000) + (a.get("tbr") or 128)) * 1000)
    return ("#EXTM3U\n"
            f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",NAME="sound",DEFAULT=YES,AUTOSELECT=YES,URI="/yt/{vid}/a.m3u8"\n'
            f'#EXT-X-STREAM-INF:BANDWIDTH={bw},RESOLUTION={v.get("width")}x{v.get("height")},'
            f'CODECS="{codecs}",AUDIO="a"\n/yt/{vid}/v.m3u8\n')


def yt_media(vid, kind):
    """YouTube's own playlist, with every piece pointed through yt_piece()."""
    f = _yt_play_formats(vid)["v" if kind == "v" else "a"]
    text = _yt_session().get(f["url"], headers=f.get("http_headers") or {}, timeout=30).text
    via = lambda u: "/yt/piece?u=" + quote(u, safe="")
    lines = []
    for line in text.splitlines():
        if line.startswith("#EXT-X-MAP:"):
            line = re.sub(r'URI="([^"]+)"', lambda m: f'URI="{via(m.group(1))}"', line)
        elif line and not line.startswith("#"):
            line = via(line)
        lines.append(line)
    return "\n".join(lines) + "\n"


def yt_piece(url):
    """Fetch one piece for the player. Only YouTube's video servers, nothing else."""
    host = re.match(r"https://([^/]+)/", url or "")
    if not host or not host.group(1).endswith(".googlevideo.com"):
        raise ValueError("not a YouTube video piece")
    for attempt in range(3):
        r = _yt_session().get(url, timeout=60)
        if r.status_code == 200:
            return r.content
        time.sleep(1 + attempt)
    raise RuntimeError(f"YouTube refused a piece ({r.status_code})")


_yt_local = threading.local()


def _yt_session():
    s = getattr(_yt_local, "s", None)
    if s is None:
        s = _yt_local.s = kickapi.requests.Session(impersonate="chrome")
    return s


def playback(page_url):
    """URL the in-app player can play (HLS for Kick/Twitch; YouTube through yt_master)."""
    m = YT_VIDEO.search(page_url)
    if m:
        _yt_play_formats(m.group(1))
        return {"url": f"/yt/{m.group(1)}/master.m3u8", "hls": True}
    urls = stream_urls(page_url, "720p60/720p/best[height<=720][acodec!=none]/best[acodec!=none]/best")
    return {"url": urls[0], "hls": ".m3u8" in urls[0] or "manifest" in urls[0]}


# ----------------------------------------------------------------- chat moments (Kick)
def find_moments_job(job, slug, vod):
    s = get_settings("kick", slug)
    cid = s.get("channel_id")
    work = ROOT / "work" / slug / f"{vod['start_time'][:10]}_{vod['id'][:8]}"
    work.mkdir(parents=True, exist_ok=True)
    job["message"] = "Reading the chat replay…"

    def on_progress(frac, n):
        job["progress"] = round(frac * 0.97, 3)
        job["message"] = f"Reading the chat replay: {frac:.0%} · {n:,} messages"

    kickapi.download_chat(cid, vod, work / "chat.jsonl", on_progress)
    job["message"] = "Scoring the moments…"
    chat = momentsmod.load_chat(work / "chat.jsonl")
    import numpy as np
    cfg = {"clip": {"count": MAX_MOMENTS, "length_s": 60, "lead_s": 45, "min_gap_s": 90, "min_score": 0.3},
           "hype_words": ["hhh", "kkk", "lol", "lmao", "wtf", "omg", "😂", "🤣", "💀", "😭", "kekw", "w9", "ههه"]}
    loud = np.zeros(int(vod["duration"]) + 1)
    bright_p = work / "brightness.npy"
    bright = np.load(bright_p) if bright_p.exists() else None
    ms, rel = momentsmod.find_moments(chat, loud, vod["duration"], cfg, bright, return_curve=True)
    # Chat activity in 5-second steps (peak of each step) for the curve under the player.
    n = len(rel) // CURVE_STEP * CURVE_STEP
    curve = rel[:n].reshape(-1, CURVE_STEP).max(axis=1) if n else rel
    return {"moments": [{"start": m["start_s"], "end": m["end_s"], "peak": m["peak_s"], "score": m["score"],
                         "chat": m["chat_x_normal"], "rel": m["chat_rel"], "sample": m["chat_sample"][:6]}
                        for m in ms],
            "curve": [round(float(x), 2) for x in curve], "step": CURVE_STEP,
            "count": int(s.get("moment_count") or 12), "kind": "chat"}


def replay_moments_job(job, slug, vod):
    """YouTube's "most replayed" graph: the parts viewers watched again the most."""
    import numpy as np
    vid = vod["id"]
    hp = ROOT / "work" / "youtube" / vid / "heatmap.json"
    if not hp.exists():
        job["message"] = "Asking YouTube for the most replayed parts…"
        youtube_video(vod["url"])
    heat = json.loads(hp.read_text(encoding="utf-8"))
    if not heat:
        raise ValueError("YouTube has no \"most replayed\" data for this video yet "
                         "(it only appears on videos with enough views). Pick the parts by hand.")
    dur = int(vod.get("duration") or heat[-1]["end_time"])
    n = dur + 1
    # Spread the ~100 heatmap points over every second, then compare with the video's usual level.
    t_mid = [(h["start_time"] + h["end_time"]) / 2 for h in heat]
    per_s = np.interp(np.arange(n), t_mid, [h["value"] for h in heat])
    # Everyone starts at 0:00, so the graph always jumps there: flatten the opening seconds.
    intro = int(min(max(10, dur * 0.03), 60, dur // 4))
    per_s[:intro] = np.minimum(per_s[:intro], per_s[intro])
    rel = per_s / max(1e-6, float(np.median(per_s)))
    length = min(60, dur)
    lead = min(20, length // 3)        # the replayed moment itself, with a little build-up
    gap = int(max(30, min(90, dur / 20)))
    picks = []
    for i in np.argsort(rel)[::-1]:
        if len(picks) >= MAX_MOMENTS or rel[i] <= 1.05:
            break
        if any(abs(int(i) - p) < gap for p in picks):
            continue
        picks.append(int(i))
    moments = []
    for p in picks:
        start = max(0, min(p - lead, dur - length))
        moments.append({"start": int(start), "end": int(start + length), "peak": p,
                        "score": round(float(rel[p]), 2), "chat": round(float(rel[p]), 1),
                        "rel": round(float(rel[p]), 3), "sample": []})
    k = n // CURVE_STEP * CURVE_STEP
    curve = rel[:k].reshape(-1, CURVE_STEP).max(axis=1) if k else rel
    return {"moments": moments, "curve": [round(float(x), 2) for x in curve], "step": CURVE_STEP,
            "count": int(get_settings("youtube", slug).get("moment_count") or 12), "kind": "replays"}


MAX_MOMENTS = 40
CURVE_STEP = 5


# ----------------------------------------------------------------- cutting raw clips
def _meta_path(cid):
    return RAW / f"{cid}.json"


KEEP_SOURCES = 3


def youtube_source(job, url):
    """YouTube only lets yt-dlp itself fetch its video files (ffmpeg gets 403), so the video
    is downloaded once at up to 1080p and every clip is cut from that copy.
    Only the last few downloads are kept, to save disk space."""
    vid = YT_VIDEO.search(url).group(1)
    out = SOURCES / f"{vid}.mp4"
    if out.exists():
        os.utime(out)  # mark as recently used
        return out
    fmt = ("bv*[height<=1080][vcodec^=avc1][protocol=https]+ba[protocol=https]"
           "/bv*[height<=1080][protocol=https]+ba[protocol=https]/b[height<=1080]/b")
    cmd = ["yt-dlp", "--no-update", "--newline", "--no-playlist", "-f", fmt, "--merge-output-format", "mp4",
           "-o", str(SOURCES / f"{vid}.part.%(ext)s"), f"https://www.youtube.com/watch?v={vid}"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace", creationflags=NOWIN)
    part, last = 0, ""   # video first, then sound
    for line in p.stdout:
        last = line.strip() or last
        if line.startswith("[download] Destination"):
            part += 1
        m = re.search(r"\[download\]\s+([\d.]+)%", line)
        if m:
            pct = float(m.group(1)) / 100
            job["progress"] = round(0.9 * ((part - 1 + pct) / 2 if part else pct), 3)
            job["message"] = (f"Downloading the video from YouTube (only the first time): "
                              f"{'video' if part <= 1 else 'sound'} {pct:.0%}")
        elif line.startswith("[Merger]"):
            job["message"] = "Putting video and sound together…"
    if p.wait() != 0:
        raise RuntimeError("YouTube download failed: " + last[-300:])
    got = next(SOURCES.glob(f"{vid}.part.mp4"), None) or next(SOURCES.glob(f"{vid}.part.*"), None)
    if not got:
        raise RuntimeError("YouTube download failed: no file")
    got.replace(out)
    for old in sorted(SOURCES.glob("*.mp4"), key=lambda f: f.stat().st_mtime, reverse=True)[KEEP_SOURCES:]:
        _delete(old)
    return out


def _yt_hls_formats(info):
    """Best HLS video up to 1080p and the original-language HLS sound, or (None, None)."""
    hls = [f for f in info.get("formats") or [] if "m3u8" in (f.get("protocol") or "")]
    vids = [f for f in hls if f.get("vcodec") not in (None, "none") and 0 < (f.get("height") or 0) <= 1080]
    auds = [f for f in hls if f.get("vcodec") == "none" and f.get("acodec") != "none"
            and "dubbed" not in (f.get("format_note") or "").lower()]
    if not vids or not auds:
        return None, None
    v = max(vids, key=lambda f: (f.get("height") or 0, (f.get("vcodec") or "").startswith("avc1"), f.get("tbr") or 0))
    a = max(auds, key=lambda f: ("original" in (f.get("format_note") or "").lower(), f.get("abr") or f.get("tbr") or 0))
    return v, a


def _hls_section(sess, fmt, start, end, folder, name, progress):
    """Download only the pieces of an HLS playlist that cover [start, end].
    Returns (file, seconds to skip inside it)."""
    headers = fmt.get("http_headers") or {}
    text = sess.get(fmt["url"], headers=headers, timeout=30).text
    init, pieces, t, dur = None, [], 0.0, None
    for line in text.splitlines():
        if line.startswith("#EXT-X-MAP:"):
            init = re.search(r'URI="([^"]+)"', line).group(1)
        elif line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line and not line.startswith("#") and dur is not None:
            pieces.append((t, dur, urljoin(fmt["url"], line)))
            t += dur
            dur = None
    pick = [p for p in pieces if p[0] + p[1] > start - 1 and p[0] < end + 1]
    if not pick:
        raise RuntimeError("That part of the video wasn't found")
    urls = ([urljoin(fmt["url"], init)] if init else []) + [p[2] for p in pick]

    def get(u):
        for attempt in range(4):
            r = sess.get(u, headers=headers, timeout=60)
            if r.status_code == 200:
                return r.content
            time.sleep(1 + attempt)
        raise RuntimeError(f"The site refused a piece of the video ({r.status_code})")

    out = folder / name
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as pool, open(out, "wb") as f:
        for data in pool.map(get, urls):
            f.write(data)
            progress(len(data))
    return out, max(0.0, start - pick[0][0])


def youtube_section(job, url, start, end, folder):
    """Fetch just the clip (plus a second either side) instead of the whole video.
    Returns [(file, skip), ...] for video and sound, or None if this video has no HLS version."""
    vid = YT_VIDEO.search(url).group(1)
    job["message"] = "Asking YouTube for the video…"
    r = _run(["yt-dlp", "--no-update", "-j", "--no-playlist", f"https://www.youtube.com/watch?v={vid}"], timeout=120)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "video not found")
    v, a = _yt_hls_formats(json.loads(r.stdout))
    if not v:
        return None
    sess = kickapi.requests.Session(impersonate="chrome")
    # rough size guess, only for the progress bar
    total = max(1, ((v.get("tbr") or 4000) + (a.get("tbr") or 128)) * 125 * (end - start + 12))
    got = {"n": 0}

    def progress(n):
        got["n"] += n
        job["progress"] = round(min(0.6, 0.6 * got["n"] / total), 3)
        job["message"] = f"Downloading only your clip from YouTube: {got['n'] / 2**20:.1f} MB"

    folder.mkdir(parents=True, exist_ok=True)
    return [_hls_section(sess, v, start, end, folder, "video.mp4", progress),
            _hls_section(sess, a, start, end, folder, "sound.mp4", progress)]


def make_clip_job(job, src, start, end, info):
    """Cut [start, end] from a VOD page URL or a local buffer file into a 1080p 16:9 clip."""
    job["src"] = src
    start, end = float(start), float(end)
    dur = end - start
    if dur <= 1 or dur > 600:
        raise ValueError("A clip must be between 1 second and 10 minutes")
    cid = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:4]
    out = RAW / f"{cid}.mp4"
    tmp = None
    if YT_VIDEO.search(src):
        tmp = SOURCES / f"part_{cid}"
        inputs = youtube_section(job, src, start, end, tmp)
        if inputs is None:  # no HLS version of this video: fall back to downloading all of it
            inputs = [(youtube_source(job, src), start)]
    elif src.startswith("http"):
        job["message"] = "finding the 1080p stream"
        urls = stream_urls(src, "1080p60/1080p/best[height<=1080]/best")
        if len(urls) == 1 and ".m3u8" in urls[0]:
            # Kick/Twitch past streams: ffmpeg's -ss on an HLS playlist only jumps to the start of
            # the ~12 s piece holding the moment, so clips began up to 12 s early. Fetch just the
            # pieces around the clip instead and cut at the exact second inside them.
            tmp = SOURCES / f"part_{cid}"
            tmp.mkdir(parents=True, exist_ok=True)
            got = {"n": 0}

            def progress(n):
                got["n"] += n
                job["message"] = f"Downloading only your clip: {got['n'] / 2**20:.1f} MB"

            sess = kickapi.requests.Session(impersonate="chrome")
            inputs = [_hls_section(sess, {"url": urls[0]}, start, end, tmp, "video.ts", progress)]
        else:
            inputs = [(u, start) for u in urls]
    else:
        local = (LIB / src.split("/media/", 1)[-1]).resolve()
        if LIB.resolve() not in local.parents:
            raise ValueError("That file is not in the video folder")
        inputs = [(str(local), start)]
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for path, skip in inputs[:2]:
        cmd += ["-ss", f"{skip:.3f}", "-i", str(path)]
    cmd += ["-t", f"{dur:.2f}", "-map", "0:v:0", "-map", ("1:a:0" if len(inputs) > 1 else "0:a:0?"),
            *video_encoder(19),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)]
    try:
        ffmpeg_progress(job, cmd, dur, "cutting")
    finally:
        if tmp:
            _delete(tmp)
    meta = dict(info, id=cid, start=float(start), end=float(end), duration=dur,
                created=datetime.now().isoformat(timespec="seconds"), source=src)
    _meta_path(cid).write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    thumb(out, min(dur / 2, 3), RAW / f"{cid}.jpg")
    return meta


def thumb(video, t, out, width=480):
    _run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video),
          "-frames:v", "1", "-vf", f"scale={width}:-2", str(out)])


def list_clips():
    out = []
    for p in sorted(RAW.glob("*.json"), reverse=True):
        m = json.loads(p.read_text(encoding="utf-8"))
        m["finals"] = [{"file": f.name, "layout": f.stem.split("__")[-1]}
                       for f in sorted(FINAL.glob(f"{m['id']}__*.mp4"))]
        out.append(m)
    return out


def delete_clip(cid):
    for f in list(RAW.glob(f"{cid}.*")) + list(FINAL.glob(f"{cid}__*")):
        f.unlink(missing_ok=True)


def frame(cid, t=None):
    """Full-size still from a raw clip, for drawing the facecam / gameplay boxes."""
    m = json.loads(_meta_path(cid).read_text(encoding="utf-8"))
    out = FRAMES / f"{cid}.jpg"
    if not out.exists():
        thumb(RAW / f"{cid}.mp4", t if t is not None else min(m["duration"] / 2, 5), out, width=1280)
    return f"/media/frames/{cid}.jpg"


# ----------------------------------------------------------------- vertical layouts
LAYOUTS = {
    "blur": "Blurred background (whole picture)",
    "crop": "Full-screen crop (follow the main box)",
    "stack": "Streamer on top, gameplay at the bottom",
}


def _box(b):
    return (f"crop=trunc(iw*{b['w']:.4f}/2)*2:trunc(ih*{b['h']:.4f}/2)*2:"
            f"trunc(iw*{b['x']:.4f}):trunc(ih*{b['y']:.4f})")


def layout_filter(layout, boxes):
    if layout == "crop":
        g = boxes["game"]
        return (f"[0:v]{_box(g)},scale=1080:1920:force_original_aspect_ratio=increase,"
                f"crop=1080:1920,fps=30,setsar=1[v]")
    if layout == "stack":
        cam, game = boxes["cam"], boxes["game"]
        # Top height follows the facecam's shape, kept between 25% and 50% of the screen.
        ratio = (cam["h"] * 9) / max(0.01, cam["w"] * 16)
        top = int(min(960, max(480, 1080 * ratio)) // 2 * 2)
        bot = 1920 - top
        return (f"[0:v]split=2[c][g];"
                f"[c]{_box(cam)},scale=1080:{top}:force_original_aspect_ratio=increase,crop=1080:{top}[ct];"
                f"[g]{_box(game)},scale=1080:{bot}:force_original_aspect_ratio=increase,crop=1080:{bot}[gb];"
                f"[ct][gb]vstack=2,fps=30,setsar=1[v]")
    return ("[0:v]split=2[a][b];"
            "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
            "boxblur=25:2,eq=brightness=-0.12[bg];"
            "[b]scale=1080:-2[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2-120,fps=30,setsar=1[v]")


def render_job(job, cid, layout, boxes):
    m = json.loads(_meta_path(cid).read_text(encoding="utf-8"))
    out = FINAL / f"{cid}__{layout}.mp4"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(RAW / f"{cid}.mp4"),
           "-filter_complex", layout_filter(layout, boxes), "-map", "[v]", "-map", "0:a?",
           *video_encoder(21),
           "-pix_fmt", "yuv420p", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", str(out)]
    ffmpeg_progress(job, cmd, m["duration"], "rendering")
    if m.get("platform") and m.get("streamer"):
        save_settings(m["platform"], m["streamer"], {"layout": layout, "boxes": boxes})
    return {"file": out.name, "url": f"/media/final/{out.name}"}


# ----------------------------------------------------------------- live buffer
class LiveRecorder:
    """Records a live stream into 10-second pieces, keeping the last 30 minutes."""
    SEG = 10
    KEEP = 180
    STALL_S = 40  # restart ffmpeg if no video arrives for this long

    def __init__(self, platform, slug, page_url):
        self.platform, self.slug, self.page_url = platform, slug, page_url
        # A fresh folder every time, so a previous recording can never get in the way.
        self.dir = LIVE / f"{platform}_{slug}_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:4]}"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.proc = None
        self.lock = threading.Lock()
        self.stop_flag = False
        self.started = time.time()
        self.error = ""
        self.grabs = []  # buffer files made from this recording
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        n = 0
        while not self.stop_flag:
            try:
                url = stream_urls(self.page_url, "1080p60/1080p/best[height<=1080]/best")[0]
            except Exception as e:
                self.error = f"stream not reachable: {e}"
                for _ in range(10):
                    if self.stop_flag:
                        break
                    time.sleep(1)
                continue
            self.error = ""
            n += 1
            # No -reconnect options: with HLS live playlists ffmpeg's reconnect makes it re-read
            # the playlist forever and never write video. If the stream drops, ffmpeg exits and
            # this loop starts it again with a fresh URL.
            cmd = ["ffmpeg", "-y", "-v", "error", "-i", url, "-map", "0:v:0", "-map", "0:a:0?",
                   "-c", "copy", "-f", "segment", "-segment_time", str(self.SEG),
                   "-reset_timestamps", "1", str(self.dir / f"r{n:02d}_%05d.ts")]
            with self.lock:
                if self.stop_flag:  # stop was pressed while we were looking up the stream
                    break
                self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                             creationflags=NOWIN)
            last_write = time.time()
            while self.proc.poll() is None and not self.stop_flag:
                self._prune()
                segs = self._segments()
                if segs:
                    last_write = max(last_write, segs[-1].stat().st_mtime)
                if time.time() - last_write > self.STALL_S:
                    # ffmpeg is running but has written nothing: restart it with a fresh URL.
                    self.error = "stream stalled, reconnecting…"
                    self.proc.kill()
                    self.proc.wait()
                    break
                for _ in range(5):
                    if self.stop_flag:
                        break
                    time.sleep(1)
            if not self.stop_flag:
                time.sleep(2)  # stream token expired or hiccup: get a fresh URL

    def _segments(self):
        return sorted(self.dir.glob("*.ts"), key=lambda p: p.stat().st_mtime)

    def _prune(self):
        segs = self._segments()
        for p in segs[:-self.KEEP]:
            p.unlink(missing_ok=True)

    def status(self):
        segs = self._segments()
        return {"recording": not self.stop_flag, "seconds": max(0, (len(segs) - 1) * self.SEG),
                "error": self.error, "slug": self.slug, "platform": self.platform}

    def grab(self, minutes):
        segs = self._segments()[:-1]  # the newest piece is still being written
        need = int(minutes * 60 / self.SEG) + 1
        segs = segs[-need:]
        if not segs:
            raise RuntimeError("Nothing recorded yet: wait a few seconds")
        bid = datetime.now().strftime("live_%Y%m%d_%H%M%S")
        lst = BUFFERS / f"{bid}.txt"
        lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in segs), encoding="utf-8")
        out = BUFFERS / f"{bid}.mp4"
        r = _run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                  "-c", "copy", "-movflags", "+faststart", str(out)])
        lst.unlink(missing_ok=True)
        if r.returncode != 0:
            raise RuntimeError("could not join the recording: " + r.stderr[-300:])
        self.grabs.append(out)
        return {"url": f"/media/buffers/{out.name}", "seconds": len(segs) * self.SEG}

    def stop(self):
        """Stop ffmpeg, wait until it has let go of its files, then delete the recording."""
        with self.lock:
            self.stop_flag = True
            proc = self.proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        self.thread.join(timeout=15)
        for f in self.grabs:
            _delete(f)
        _delete(self.dir)


def _delete(p):
    """Delete a file or folder, retrying while Windows still has it locked."""
    p = Path(p)
    for _ in range(10):
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink(missing_ok=True)
            return True
        except OSError:
            time.sleep(0.5)
    return False


def _clean_old_recordings():
    """Recordings left over from a crash or a closed window: they're of no use anymore.
    A recording that is still running (in another open copy of the app) writes a new
    piece every 10 seconds, so anything touched in the last few minutes is left alone."""
    now = time.time()

    def newest(p):
        times = [f.stat().st_mtime for f in p.rglob("*")] if p.is_dir() else []
        return max(times + [p.stat().st_mtime])

    for d in LIVE.glob("*"):
        if now - newest(d) > 120:
            _delete(d)
    for f in BUFFERS.glob("live_*"):
        if now - f.stat().st_mtime > 6 * 3600:   # a grabbed piece may be open in an editor
            _delete(f)


RECORDER = {"r": None}


def live_start(platform, slug, page_url):
    live_stop()
    RECORDER["r"] = LiveRecorder(platform, slug, page_url)
    return RECORDER["r"].status()


def live_stop():
    r = RECORDER["r"]
    if r:
        if any(j["status"] == "running" and j["kind"] == "clip" and j.get("src", "").startswith("/media/buffers/")
               for j in JOBS.values()):
            raise ValueError("A clip is being cut from this recording: wait for it to finish")
        RECORDER["r"] = None
        r.stop()
    return {"recording": False, "deleted": bool(r)}


def live_status():
    return RECORDER["r"].status() if RECORDER["r"] else {"recording": False}


def live_grab(minutes):
    if not RECORDER["r"]:
        raise RuntimeError("Not recording: press Watch live first")
    return RECORDER["r"].grab(float(minutes))


# ----------------------------------------------------------------- accounts and publishing
PUBLISH = {
    "tiktok": {"name": "TikTok", "upload": "https://www.tiktok.com/tiktokstudio/upload",
               "login": "https://www.tiktok.com/login"},
    "youtube": {"name": "YouTube Shorts", "upload": "https://www.youtube.com/upload",
                "login": "https://accounts.google.com/"},
    "instagram": {"name": "Instagram Reels", "upload": "https://www.instagram.com/",
                  "login": "https://www.instagram.com/accounts/login/"},
    "facebook": {"name": "Facebook Reels", "upload": "https://www.facebook.com/reels/create",
                 "login": "https://www.facebook.com/login"},
}
ACCOUNTS = DATA / "accounts.json"


def accounts():
    return json.loads(ACCOUNTS.read_text(encoding="utf-8")) if ACCOUNTS.exists() else []


def add_account(platform, username):
    if platform not in PUBLISH:
        raise ValueError("Unknown platform")
    username = username.strip().lstrip("@")
    if not username:
        raise ValueError("Type the account's username")
    acc = accounts()
    a = {"id": uuid.uuid4().hex[:8], "platform": platform, "username": username}
    acc.append(a)
    ACCOUNTS.write_text(json.dumps(acc, indent=2), encoding="utf-8")
    return a


def remove_account(aid):
    acc = [a for a in accounts() if a["id"] != aid]
    ACCOUNTS.write_text(json.dumps(acc, indent=2), encoding="utf-8")
    shutil.rmtree(PROFILES / aid, ignore_errors=True)


def _browser():
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        if Path(p).exists():
            return p
    raise RuntimeError("Edge or Chrome not found")


def open_account(aid, what="upload"):
    """Open the account's own browser window (its own profile, so it stays logged in)."""
    a = next((x for x in accounts() if x["id"] == aid), None)
    if not a:
        raise ValueError("Account not found")
    url = PUBLISH[a["platform"]][what]
    subprocess.Popen([_browser(), f"--user-data-dir={PROFILES / aid}", "--no-first-run",
                      "--new-window", url], creationflags=NOWIN)
    return a


def publish(final_file, account_ids, caption):
    f = (FINAL / Path(final_file).name).resolve()
    if not f.exists():
        raise ValueError("Clip not found")
    cid = f.stem.split("__")[0]
    m = json.loads(_meta_path(cid).read_text(encoding="utf-8"))
    if m.get("platform") and not get_settings(m["platform"], m["streamer"]).get("permission"):
        raise PermissionError("Tick 'I have permission' for this streamer first (Find & Clip tab)")
    if caption:
        subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $input"],
                       input=caption, text=True, encoding="utf-8", creationflags=NOWIN)
    opened = [open_account(aid)["username"] for aid in account_ids]
    subprocess.Popen(["explorer", "/select,", str(f)], creationflags=NOWIN)
    return {"opened": opened, "file": str(f)}


# ----------------------------------------------------------------- updates
PY = sys.executable
PIP_PACKAGES = ["curl_cffi", "pywebview", "numpy"]


def _github_latest(repo):
    try:
        r = kickapi.session().get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=20)
        return r.json().get("tag_name")
    except Exception:
        return None


def check_updates():
    items = []
    cur = _run(["yt-dlp", "--no-update", "--version"]).stdout.strip()
    latest = _github_latest("yt-dlp/yt-dlp")
    items.append({"id": "yt-dlp", "name": "yt-dlp (downloads streams; Kick and Twitch change often)",
                  "current": cur, "latest": latest or "?",
                  "update": bool(latest and latest.lstrip("v") != cur)})
    if FROZEN:   # installed program: Python parts and ffmpeg are built in, only yt-dlp updates itself
        items.append({"id": "app", "name": "This app", "current": APP_VERSION,
                      "latest": "no update server set up yet", "update": False})
        return {"items": items, "count": sum(1 for i in items if i["update"])}
    r = _run([PY, "-m", "pip", "list", "--outdated", "--format=json", "--disable-pip-version-check"], timeout=120)
    try:
        outdated = {p["name"].lower().replace("-", "_"): p for p in json.loads(r.stdout or "[]")}
    except json.JSONDecodeError:
        outdated = {}
    for name in PIP_PACKAGES:
        o = outdated.get(name.lower())
        items.append({"id": f"pip:{name}", "name": f"Python package {name}",
                      "current": o["version"] if o else "up to date",
                      "latest": o["latest_version"] if o else "", "update": bool(o)})
    ff = _run(["ffmpeg", "-version"]).stdout.split("\n")[0].split(" ")
    ff_cur, ff_new = ff[2] if len(ff) > 2 else "?", ""
    w = _run(["winget", "list", "--id", "Gyan.FFmpeg", "--exact", "--disable-interactivity",
              "--accept-source-agreements"], timeout=60)
    for line in w.stdout.splitlines():
        if "Gyan.FFmpeg" in line:
            cols = line.split()
            i = cols.index("Gyan.FFmpeg")
            if len(cols) > i + 3 and cols[-1] == "winget":
                ff_new = cols[i + 2]  # Version, Available, Source
    items.append({"id": "ffmpeg", "name": "ffmpeg (video engine)", "current": ff_cur,
                  "latest": ff_new or "up to date", "update": bool(ff_new)})
    items.append({"id": "app", "name": "This app", "current": APP_VERSION,
                  "latest": "no update server set up yet", "update": False})
    return {"items": items, "count": sum(1 for i in items if i["update"])}


def install_updates_job(job, ids):
    done = []
    for i, uid in enumerate(ids):
        job["progress"] = i / max(1, len(ids))
        job["message"] = f"updating {uid}"
        if uid == "yt-dlp":
            r = _run(["yt-dlp", "-U"], timeout=300)
        elif uid.startswith("pip:"):
            r = _run([PY, "-m", "pip", "install", "-U", uid[4:]], timeout=600)
        elif uid == "ffmpeg":
            r = _run(["winget", "upgrade", "--id", "Gyan.FFmpeg", "--accept-source-agreements",
                      "--accept-package-agreements", "--disable-interactivity"], timeout=900)
        else:
            continue
        done.append({"id": uid, "ok": r.returncode == 0,
                     "log": (r.stdout + r.stderr).strip().splitlines()[-1:] if (r.stdout + r.stderr).strip() else []})
    return {"done": done, "restart": any(d["id"].startswith("pip:") and d["ok"] for d in done)}


# ----------------------------------------------------------------- app settings
def _folder_info(p):
    p = Path(p)
    try:
        du = shutil.disk_usage(p.anchor or p)
        free, total = du.free, du.total
    except OSError:
        free = total = 0
    used = sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0
    return {"path": str(p), "free": free, "total": total, "used": used}


def app_settings():
    return {"library": _folder_info(LIB), "default_library": str(DEFAULT_LIB)}


def set_library_job(job, path, move):
    """Switch the video folder; with move=True carry the existing videos over."""
    new = Path(path).expanduser()
    if not new.is_absolute():
        raise ValueError("Choose a full folder path, like D:\\Videos\\Clips")
    if RECORDER["r"]:
        raise ValueError("Stop the live recording first")
    if any(j["status"] == "running" and j is not job and j["kind"] in ("clip", "render")
           for j in JOBS.values()):
        raise ValueError("Wait for the clip or render that is running to finish")
    old = LIB
    if new.resolve() == old.resolve():
        return app_settings()
    if old.resolve() in new.resolve().parents:
        raise ValueError("The new folder can't be inside the current one")
    new.mkdir(parents=True, exist_ok=True)
    if move:
        files = [f for d in LIB_SUBDIRS if d != "live" for f in (old / d).glob("*") if f.is_file()]
        need = sum(f.stat().st_size for f in files)
        if need > shutil.disk_usage(new.anchor).free - 200 * 2**20:
            raise ValueError(f"Not enough free space there for {need / 2**30:.1f} GB of videos")
        for i, f in enumerate(files):
            job["progress"] = i / max(1, len(files))
            job["message"] = f"Moving {i + 1} of {len(files)}: {f.name}"
            (new / f.parent.name).mkdir(parents=True, exist_ok=True)
            shutil.move(str(f), str(new / f.parent.name / f.name))
    _use_library(new)
    cfg = load_config()
    cfg["library"] = str(new)
    save_config(cfg)
    return app_settings()


def pick_folder():
    """Native folder picker (only inside the app window)."""
    try:
        import webview
        win = webview.windows[0]
    except (ImportError, IndexError):
        return {"path": None}
    kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
    res = win.create_file_dialog(kind, directory=str(LIB))
    if isinstance(res, str):
        return {"path": res}
    return {"path": res[0] if res else None}


def open_folder():
    subprocess.Popen(["explorer", str(LIB)])
    return {"ok": True}
