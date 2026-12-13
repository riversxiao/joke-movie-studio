"""Validate source-bound RGB/depth motion inputs for explicit depth control."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from fractions import Fraction
from pathlib import Path

ROUTE = "h3_ref2va_depth"


def _asset(base: Path, obj: dict) -> tuple[Path, str]:
    name, sha = obj["file"], obj["sha256"]
    path = (base / name).resolve()
    if not isinstance(name, str) or Path(name).is_absolute() or not path.is_relative_to(base):
        raise ValueError("motion assets must be local relative files below the manifest")
    if path.suffix.lower() not in {".mp4", ".mov"} or not path.is_file():
        raise ValueError("motion asset must be an existing local MP4 or MOV")
    with path.open("rb") as f:
        if not re.fullmatch(r"[0-9a-f]{64}", sha) or hashlib.file_digest(f, "sha256").hexdigest() != sha:
            raise ValueError("motion asset SHA-256 mismatch")
    return path, sha


def probe(path: Path) -> tuple[int, int, int, Fraction, Fraction]:
    out = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
                          "-select_streams", "v:0", "-count_frames", "-show_entries",
                          "stream=width,height,nb_read_frames,avg_frame_rate,r_frame_rate,duration",
                          "-of", "json", str(path)], check=True, text=True, capture_output=True, timeout=25)
    streams = json.loads(out.stdout)["streams"]
    if len(streams) != 1:
        raise ValueError("motion asset needs one readable primary video track")
    s = streams[0]
    rate = Fraction(s["avg_frame_rate"])
    duration = Fraction(s["duration"])
    if not 1 <= rate <= 60 or duration <= 0 or Fraction(s["r_frame_rate"]) != rate:
        raise ValueError("normalize the motion pair to the same supported constant frame rate")
    return int(s["width"]), int(s["height"]), int(s["nb_read_frames"]), rate, duration


def load_motion(path: Path | None, plan: dict) -> dict:
    """Accept only byte-verified, uncropped-in-time, aligned RGB/depth pairs.

    Physical depth correctness still needs visual review; this is a file/lock
    preflight, never a provider call or a substitute for generating the depth.
    """
    if path is None:
        return {}
    path = path.resolve()
    info = json.loads(path.read_text(encoding="utf-8"))
    if info.get("version") != 1 or info.get("video_id") != plan["video_id"] or info.get("route") != ROUTE:
        raise ValueError("motion manifest must match the source and explicit depth route")
    takes = {t["take_id"]: t for t in plan["takes"]}
    entries = info.get("takes")
    if not isinstance(entries, list):
        raise ValueError("motion manifest needs a take list")
    out = {}
    for entry in entries:
        tid = entry["take_id"]
        if tid not in takes or tid in out:
            raise ValueError("motion take ID unknown or duplicated")
        take = takes[tid]
        for key in ("source_start_ms", "source_end_ms"):
            if entry.get(key) != take[key]:
                raise ValueError("motion source timecodes do not match the storyboard")
        producer = entry.get("depth_model")
        if not isinstance(producer, str) or not producer.strip():
            raise ValueError("record the actual depth extractor")
        rgb, rgb_sha = _asset(path.parent, entry["source_rgb"])
        depth, depth_sha = _asset(path.parent, entry["depth"])
        if rgb == depth or rgb_sha == depth_sha:
            raise ValueError("RGB and depth must be distinct assets")
        meta = probe(rgb)
        observed = probe(depth)
        if meta != observed:
            raise ValueError("RGB/depth canvas, frame count, fps or duration do not match")
        w,h,n,fps,duration = meta
        wanted = Fraction(take["source_end_ms"] - take["source_start_ms"], 1000)
        if min(w,h,n) < 2 or abs(duration - wanted) > 1/fps or abs(Fraction(n,1)/fps-duration) > 1/fps:
            raise ValueError("motion assets do not cover exactly the planned action span")
        out[tid] = {"route": ROUTE, "source_start_ms": take["source_start_ms"],
                    "source_end_ms": take["source_end_ms"],
                    "source_rgb_sha256": rgb_sha, "depth_sha256": depth_sha,
                    "depth_model": producer, "size": [w,h], "frames": n, "fps": str(fps)}
    return out
