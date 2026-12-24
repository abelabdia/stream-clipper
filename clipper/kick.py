"""Kick API access: list VODs and download a VOD's chat replay."""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from curl_cffi import requests

WEB = "https://web.kick.com/api/v1"

_local = threading.local()


def session():
    """One curl_cffi session per thread (sessions are not thread-safe)."""
    s = getattr(_local, "session", None)
    if s is None:
        s = _local.session = requests.Session(impersonate="chrome")
    return s


def _get(url, **params):
    for attempt in range(5):
        r = session().get(url, params=params or None, timeout=30)
        if r.status_code == 200:
            return r.json()
        if r.status_code in (429, 500, 502, 503):
            time.sleep(2 + attempt * 3)
            continue
        raise RuntimeError(f"GET {url} -> {r.status_code}: {r.text[:200]}")
    raise RuntimeError(f"GET {url} kept failing")


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def list_vods(channel_id):
    """Most recent VODs first: id, title, start/end time, duration, url."""
    data = _get(f"{WEB}/channels/{channel_id}/videos")["data"]
    out = []
    for v in data:
        out.append({
            "id": v["id"],
            "title": v.get("title") or v.get("session_title") or "",
            "start_time": v["start_time"],
            "end_time": v.get("end_time"),
            "duration": v.get("duration"),
            "language": v.get("language"),
            "expires": v.get("original_expires_at"),
            "url": f"https://kick.com/{v['channel']['slug']}/videos/{v['id']}",
        })
    return out


def get_vod(channel_id, vod_id):
    for v in list_vods(channel_id):
        if v["id"] == vod_id or v["id"].startswith(vod_id):
            return v
    raise SystemExit(f"VOD {vod_id} not found in the channel's recent videos")


SLICE_S = 300      # each worker pages backwards through 5 minutes of stream
WORKERS = 8


def _chat_slice(url, s0, s1, start, progress):
    """Page backwards from s1 until we pass s0; return messages with s0 <= t < s1."""
    cursor = str(int(s1.timestamp() * 1_000_000))
    out, covered, counted = {}, 0.0, 0
    while True:
        d = _get(url, cursor=cursor)["data"]
        msgs = d.get("messages") or []
        oldest = None
        for m in msgs:
            t = parse_ts(m["created_at"])
            oldest = t if oldest is None or t < oldest else oldest
            if s0 <= t < s1:
                out[m["id"]] = {
                    "t": round((t - start).total_seconds(), 1),
                    "user": (m.get("sender") or {}).get("username"),
                    "text": m.get("content") or "",
                }
        if oldest is not None:
            now = min((s1 - oldest).total_seconds(), (s1 - s0).total_seconds())
            progress(max(0.0, now - covered), len(out) - counted)
            covered, counted = max(covered, now), len(out)
        nxt = d.get("cursor")
        if not msgs or not nxt or nxt == cursor or (oldest is not None and oldest < s0):
            break
        cursor = nxt
    progress((s1 - s0).total_seconds() - covered, 0)
    return out


def download_chat(channel_id, vod, out_path: Path, on_progress=None):
    """Download a VOD's chat replay, several 5-minute slices at a time.

    Kick returns ~24 messages per request and each page's cursor depends on the
    previous one, so a single walk is slow. Cursors are plain microsecond
    timestamps, so every slice can start its own walk from its own end time.
    Writes one JSON object per line: {t: seconds into VOD, user, text}.
    """
    if out_path.exists():
        print(f"  chat already downloaded: {out_path.name}")
        return
    start = parse_ts(vod["start_time"])
    end = parse_ts(vod["end_time"]) if vod.get("end_time") else None
    if end is None:
        end = datetime.fromtimestamp(start.timestamp() + vod["duration"], timezone.utc)
    end = datetime.fromtimestamp(end.timestamp() + 1, timezone.utc)  # include the last second
    total = (end - start).total_seconds()
    url = f"{WEB}/chat/{channel_id}/history"

    slices, t = [], start.timestamp()
    while t < end.timestamp():
        t1 = min(t + SLICE_S, end.timestamp())
        slices.append((datetime.fromtimestamp(t, timezone.utc), datetime.fromtimestamp(t1, timezone.utc)))
        t = t1

    lock = threading.Lock()
    state = {"secs": 0.0, "msgs": 0, "last": 0.0}

    def progress(secs, n_new):
        with lock:
            state["secs"] += secs
            state["msgs"] += n_new
            frac = min(1.0, state["secs"] / total)
            if on_progress:
                on_progress(frac, state["msgs"])
            if time.time() - state["last"] > 5:
                state["last"] = time.time()
                print(f"  chat: {frac:.0%} of stream")

    rows = {}
    with ThreadPoolExecutor(WORKERS) as pool:
        futs = [pool.submit(_chat_slice, url, s0, s1, start, progress) for s0, s1 in slices]
        for f in futs:
            rows.update(f.result())
    rows = sorted(rows.values(), key=lambda r: r["t"])
    tmp = out_path.with_suffix(".part")
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(out_path)
    print(f"  chat: {len(rows)} messages saved ({len(slices)} slices)")
