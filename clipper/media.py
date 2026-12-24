"""Video side: low-res analysis copy, loudness curve, and vertical clip rendering."""
import subprocess
from pathlib import Path

import numpy as np


_ENCODER = []


def _probe_encoder(name, args):
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=640x360:d=0.2",
                        "-frames:v", "3", "-c:v", name] + args + ["-f", "null", "-"],
                       capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode == 0


def video_encoder(q):
    """ffmpeg arguments for an H.264 encode at quality q (lower = better, ~19-23).
    Uses the graphics card when there is one (NVIDIA, then Intel, then AMD), else the processor."""
    if not _ENCODER:
        for name, test in (("h264_nvenc", []), ("h264_qsv", []), ("h264_amf", [])):
            if _probe_encoder(name, test):
                _ENCODER.append(name)
                break
        else:
            _ENCODER.append("libx264")
    e = _ENCODER[0]
    if e == "h264_nvenc":
        return ["-c:v", e, "-preset", "p5", "-rc", "vbr", "-cq", str(q), "-b:v", "0"]
    if e == "h264_qsv":
        return ["-c:v", e, "-preset", "medium", "-global_quality", str(q)]
    if e == "h264_amf":
        return ["-c:v", e, "-quality", "balanced", "-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q + 2)]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(q)]



def run(cmd, **kw):
    return subprocess.run(cmd, check=True, **kw)


def download_lowres(vod_url, out_path: Path):
    """160p copy (~100 MB per hour) used only for analysis and previews."""
    if out_path.exists():
        print(f"  low-res copy already downloaded: {out_path.name}")
        return
    run(["yt-dlp", "--no-update", "-q", "--progress", "-f", "160p/worst",
         "-o", str(out_path), vod_url])


def loudness_per_second(video_path: Path):
    """RMS loudness in dB for each second of the video."""
    sr = 8000
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video_path), "-vn", "-ac", "1",
         "-ar", str(sr), "-f", "s16le", "-"],
        check=True, stdout=subprocess.PIPE)
    a = np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    n = len(a) // sr
    a = a[: n * sr].reshape(n, sr)
    rms = np.sqrt((a ** 2).mean(axis=1) + 1e-10)
    return 20 * np.log10(rms)


def brightness_per_second(video_path: Path):
    """Average picture brightness (0-255) for each second, from a tiny greyscale copy.

    Used to skip moments where the camera feed dropped (black screen with only the overlay).
    """
    w, h = 32, 18
    p = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video_path), "-an",
         "-vf", f"fps=1,scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
        check=True, stdout=subprocess.PIPE)
    f = np.frombuffer(p.stdout, dtype=np.uint8)
    n = len(f) // (w * h)
    frames = f[: n * w * h].reshape(n, h, w).astype(np.float32)
    # Median rather than mean, so a bright overlay box doesn't hide a black picture.
    return np.median(frames.reshape(n, -1), axis=1)


def stream_url(vod_url, quality="1080p60/1080p/720p60/best"):
    p = subprocess.run(["yt-dlp", "--no-update", "-g", "-f", quality, vod_url],
                       check=True, capture_output=True, text=True)
    return p.stdout.strip().splitlines()[0]


def _filters(layout):
    if layout == "crop":
        # Fill the whole phone screen with the centre of the frame.
        return "[0:v]scale=-2:1920,crop=1080:1920,fps=30,setsar=1[v]"
    # "blur": full 16:9 frame in the middle, enlarged blurred copy behind it.
    return (
        "[0:v]split=2[a][b];"
        "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "boxblur=25:2,eq=brightness=-0.12[bg];"
        "[b]scale=1080:-2[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2-120,fps=30,setsar=1[v]"
    )


def render_clip(src, start, length, out_path: Path, layout="blur"):
    """Cut [start, start+length] from src (file or HLS URL) into a 1080x1920 MP4."""
    cmd = [
        "ffmpeg", "-y", "-v", "error", "-stats",
        "-ss", f"{max(0, start):.2f}", "-i", str(src), "-t", f"{length:.2f}",
        "-filter_complex", _filters(layout), "-map", "[v]", "-map", "0:a?",
        *video_encoder(21),
        "-pix_fmt", "yuv420p",
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart", str(out_path),
    ]
    run(cmd)


def thumbnail(src, t, out_path: Path):
    run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(src),
         "-frames:v", "1", "-vf", "scale=320:-2", str(out_path)])
