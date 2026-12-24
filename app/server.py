"""Local web server for the app window: static UI, media files (with seeking), JSON API.
Listens on localhost only."""
import json
import mimetypes
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import core

STATIC = Path(__file__).resolve().parent / "static"
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("application/javascript", ".js")


def _safe(base: Path, rel: str):
    p = (base / rel).resolve()
    if base.resolve() not in p.parents and p != base.resolve():
        return None
    return p


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # ------------------------------------------------------------ helpers
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, p: Path):
        if not p or not p.is_file():
            self.send_error(404)
            return
        size = p.stat().st_size
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            if a:
                start = int(a)
                end = int(b) if b else size - 1
            else:
                start = max(0, size - int(b))
            end = min(end, size - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            with open(p, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            pass

    def _bytes(self, data, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            pass

    def _yt(self, rest, q):
        """The YouTube player's playlists and pieces, fetched by the app (see core.yt_*)."""
        try:
            if rest == "piece":
                return self._bytes(core.yt_piece(q.get("u")), "video/mp4")
            vid, _, name = rest.partition("/")
            if name == "master.m3u8":
                text = core.yt_master(vid)
            elif name in ("v.m3u8", "a.m3u8"):
                text = core.yt_media(vid, name[0])
            else:
                return self.send_error(404)
            return self._bytes(text.encode("utf-8"), "application/vnd.apple.mpegurl")
        except Exception as e:
            traceback.print_exc()
            return self.send_error(502, str(e)[:200])

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    # ------------------------------------------------------------ routes
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        path = u.path
        if path in ("/", "/index.html"):
            return self._file(STATIC / "index.html")
        if path.startswith("/static/"):
            return self._file(_safe(STATIC, path[8:]))
        if path.startswith("/media/"):
            return self._file(_safe(core.LIB, path[7:]))
        if path.startswith("/yt/"):
            return self._yt(path[4:], q)
        if path == "/api/vodthumb":
            try:
                return self._file(core.vod_thumb(q["id"], q.get("t", 60), q["url"]))
            except Exception:
                return self.send_error(404)
        if path.startswith("/api/"):
            return self._api("GET", path[5:], q, {})
        self.send_error(404)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path.startswith("/api/"):
            return self._api("POST", u.path[5:], {}, self._body())
        self.send_error(404)

    def _api(self, method, route, q, b):
        try:
            self._json(self._route(method, route, q, b))
        except (ValueError, PermissionError) as e:
            self._json({"error": str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            self._json({"error": str(e)}, 500)

    def _route(self, m, r, q, b):
        c = core
        if r == "info":
            return {"version": c.APP_VERSION, "layouts": c.LAYOUTS,
                    "publish": {k: v["name"] for k, v in c.PUBLISH.items()}}
        if r == "channel":
            return c.channel(q["platform"], q["name"])
        if r == "vods":
            return c.vods(q["platform"], q["name"])
        if r == "playback":
            return c.playback(q["url"])
        if r == "settings" and m == "POST":
            return c.save_settings(b["platform"], b["slug"], b["changes"])
        if r == "settings":
            return c.get_settings(q["platform"], q["slug"])
        if r == "moments":
            fn = c.replay_moments_job if b.get("platform") == "youtube" else c.find_moments_job
            return c.start_job("moments", fn, b["slug"], b["vod"])
        if r == "clip":
            return c.start_job("clip", c.make_clip_job, b["src"], b["start"], b["end"], b["info"])
        if r == "clips":
            return c.list_clips()
        if r == "clip/delete":
            c.delete_clip(b["id"])
            return {"ok": True}
        if r == "frame":
            return {"url": c.frame(q["id"])}
        if r == "render":
            return c.start_job("render", c.render_job, b["id"], b["layout"], b["boxes"])
        if r.startswith("job/"):
            j = c.JOBS.get(r[4:])
            if not j:
                raise ValueError("unknown job")
            return j
        if r == "live/start":
            return c.live_start(b["platform"], b["slug"], b["url"])
        if r == "live/stop":
            return c.live_stop()
        if r == "live/status":
            return c.live_status()
        if r == "live/grab":
            return c.live_grab(b["minutes"])
        if r == "accounts" and m == "GET":
            return c.accounts()
        if r == "accounts/add":
            return c.add_account(b["platform"], b["username"])
        if r == "accounts/remove":
            c.remove_account(b["id"])
            return {"ok": True}
        if r == "accounts/login":
            return c.open_account(b["id"], "login")
        if r == "publish":
            return c.publish(b["file"], b["accounts"], b.get("caption", ""))
        if r == "app-settings" and m == "GET":
            return c.app_settings()
        if r == "app-settings/library":
            return c.start_job("library", c.set_library_job, b["path"], bool(b.get("move")))
        if r == "app-settings/pick":
            return c.pick_folder()
        if r == "app-settings/open":
            return c.open_folder()
        if r == "updates":
            return c.check_updates()
        if r == "updates/install":
            return c.start_job("updates", c.install_updates_job, b["ids"])
        raise ValueError(f"unknown route {r}")


def serve(port=0):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    return httpd
