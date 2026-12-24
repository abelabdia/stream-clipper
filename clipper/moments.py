"""Find the best moments of a stream from chat activity and audio loudness."""
import json
import re
from pathlib import Path

import numpy as np

EMOTE = re.compile(r"\[emote:\d+:[^\]]*\]")


def load_chat(path: Path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _smooth(x, w):
    if w <= 1:
        return x
    k = np.ones(w) / w
    return np.convolve(x, k, mode="same")


def _rolling_median(x, w):
    # Coarse rolling median: median of each block, interpolated back to seconds.
    n = len(x)
    centers, meds = [], []
    for i in range(0, n, max(1, w // 4)):
        lo, hi = max(0, i - w // 2), min(n, i + w // 2)
        centers.append(i)
        meds.append(np.median(x[lo:hi]))
    return np.interp(np.arange(n), centers, meds)


def chat_signal(chat, duration, hype_words):
    """Weighted messages per second: hype words and emote spam count extra."""
    hype = [w.lower() for w in hype_words]
    sig = np.zeros(int(duration) + 1)
    for m in chat:
        i = int(m["t"])
        if i >= len(sig):
            continue
        text = m["text"].lower()
        w = 1.0
        if any(h in text for h in hype):
            w += 1.0
        if EMOTE.search(text) and not EMOTE.sub("", text).strip():
            w += 0.5
        sig[i] += w
    return sig


def find_moments(chat, loud_db, duration, cfg, bright=None, return_curve=False):
    """Best moments, highest score first. With return_curve=True also returns
    chat activity per second (1.0 = normal chat, 3.0 = three times normal)."""
    c = cfg["clip"]
    n = int(duration) + 1
    dark = np.zeros(n, dtype=bool)
    if bright is not None:
        m = min(n, len(bright))
        dark[:m] = bright[:m] < 18
    chat_sig = _smooth(chat_signal(chat, duration, cfg.get("hype_words", [])), 10)
    chat_base = _rolling_median(chat_sig, 600) + 0.5
    chat_rel = chat_sig / chat_base  # 1.0 = normal, 3.0 = three times the usual chat

    loud = np.full(n, np.median(loud_db))
    loud[: min(n, len(loud_db))] = loud_db[:n]
    loud = _smooth(loud, 3)
    loud_z = (loud - _rolling_median(loud, 600)) / (np.std(loud) + 1e-6)

    # Chat reacts a few seconds after the moment: look back for a loud peak.
    loud_back = np.array([loud_z[max(0, i - c["lead_s"]): i + 1].max() for i in range(n)])
    score = (chat_rel - 1.0) + 0.5 * np.clip(loud_back, 0, None)

    picks = []
    order = np.argsort(score)[::-1]
    for i in order:
        if len(picks) >= c["count"]:
            break
        if score[i] <= c.get("min_score", 0.5):
            break
        if i < 60 or i > n - 30:  # skip stream intro/outro
            continue
        if any(abs(i - p) < c["min_gap_s"] for p in picks):
            continue
        s0 = max(0, i - c["lead_s"])
        if dark[s0: s0 + c["length_s"]].mean() > 0.2:  # camera feed down for >20% of the clip
            continue
        picks.append(int(i))

    moments = []
    for rank, peak in enumerate(sorted(picks, key=lambda p: -score[p]), 1):
        start = max(0, peak - c["lead_s"])
        end = min(duration, start + c["length_s"])
        sample = [m["text"] for m in chat if peak - 15 <= m["t"] <= peak + 5]
        moments.append({
            "rank": rank,
            "peak_s": peak,
            "start_s": int(start),
            "end_s": int(end),
            "score": round(float(score[peak]), 2),
            "chat_x_normal": round(float(chat_rel[peak]), 1),
            "chat_rel": round(float(chat_rel[peak]), 3),
            "loud_z": round(float(loud_back[peak]), 2),
            "chat_sample": sample[:25],
        })
    if return_curve:
        return moments, chat_rel
    return moments
