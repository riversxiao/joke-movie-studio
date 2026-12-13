"""REA discovery and time-coded evidence intake; Python standard library only.

Fetch public metadata (not media/captions) with YOUTUBE_API_KEY set:
    python -m rea_workflow.sources @first @second --pages 2 > feed.json
Offline: load_feed("feed.json") also accepts a local object such as
{"channels":[{"channel_id":"creator","videos":[{"video_id":"aB123456789",
"title":"Example","published_at":"2026-01-01T00:00:00Z","views":500000,
"duration_ms":17500}]}]}. A duration match does NOT establish aspect ratio,
Shorts status or permission to reuse a work. Keep evidence private and use
only copies you may process. The ingest step never invents missing beats.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


def _object(value, field):
    if not isinstance(value, dict):
        raise ValueError(f"{field}: expected an object")
    return value


def _read(value):
    if isinstance(value, (str, os.PathLike)):
        value = json.loads(Path(value).read_text(encoding="utf-8-sig"))
    return _object(value, "input")


def _array(obj, key, *, required=False):
    value = obj.get(key)
    if not isinstance(value, list) or (required and not value):
        raise ValueError(f"{key}: expected {'a non-empty' if required else 'an'} array")
    return [_object(row, key) for row in value]


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}: expected non-empty text")
    return value.strip()


def _int(value, field, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field}: expected integer >= {minimum}")
    return value


def _instant(value):
    date = datetime.fromisoformat(_text(value, "published_at").replace("Z", "+00:00"))
    if date.tzinfo is None:
        raise ValueError("published_at: timezone required")
    return date.astimezone(timezone.utc)


@dataclass(frozen=True)
class SourceCandidate:
    channel_id: str
    video_id: str
    title: str
    views: int
    published_at: str
    duration_ms: int

    def __post_init__(self):
        _text(self.channel_id, "channel_id")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", _text(self.video_id, "video_id")):
            raise ValueError("invalid YouTube video_id")
        if self.video_id != self.video_id.strip() or self.channel_id != self.channel_id.strip():
            raise ValueError("whitespace around ID")
        _text(self.title, "title")
        _int(self.views, "views")
        _int(self.duration_ms, "duration_ms", 1)
        _instant(self.published_at)

    @property
    def url(self):
        return f"https://www.youtube.com/watch?v={self.video_id}"

    def to_dict(self):
        return {**asdict(self), "url": self.url}


def _dedupe(records):
    # Do not silently combine a row with a different creator's evidence.
    unique = {}
    for entry in records:
        old = unique.get(entry.video_id)
        if old:
            if (old.channel_id != entry.channel_id or
                    _instant(old.published_at) != _instant(entry.published_at)):
                raise ValueError(f"contradictory metadata for {entry.video_id}")
            entry = max((old, entry), key=lambda c: (c.views, c.title, c.duration_ms, c.published_at))
        unique[entry.video_id] = entry
    return list(unique.values())


def load_feed(path_or_dict):
    """Read one or more channels, retaining one snapshot per YouTube ID."""
    rows = []
    for group in _array(_read(path_or_dict), "channels", required=True):
        channel = _text(group.get("channel_id"), "channel_id")
        for row in _array(group, "videos"):
            if row.get("channel_id", channel) != channel:
                raise ValueError("video channel does not match its feed")
            rows.append(SourceCandidate(channel, row.get("video_id"), row.get("title"),
                                        row.get("views"), row.get("published_at"),
                                        row.get("duration_ms")))
    return _dedupe(rows)


def select_viral(candidates, *, min_views=100_000, min_lift=2.0, limit=10,
                 seen=(), max_duration_ms=180_000):
    """Absolute threshold AND lift vs same-channel, short-duration peers.

    With <3 peers the absolute floor alone applies (cold start). Seen videos
    still inform the baseline. Sort strongest reach first; ties break by UTC
    release date, then ID. Set limit=None to return the entire backlog.
    """
    _int(min_views, "min_views")
    _int(max_duration_ms, "max_duration_ms", 1)
    if limit is not None:
        _int(limit, "limit")
    if (type(min_lift) not in (float, int) or not math.isfinite(min_lift)
            or min_lift < 0):
        raise ValueError("min_lift must be finite and non-negative")
    seen = {seen} if isinstance(seen, str) else set(seen)
    channels = defaultdict(list)
    for record in _dedupe(candidates):
        if record.duration_ms <= max_duration_ms:
            channels[record.channel_id].append(record)
    eligible = []
    for records in channels.values():
        baseline = median(item.views for item in records)
        for item in records:
            if item.video_id in seen or item.views < min_views:
                continue
            if len(records) >= 4 and item.views < max(1, baseline) * min_lift:
                continue
            eligible.append(item)
    eligible.sort(key=lambda item: (-item.views, -_instant(item.published_at).timestamp(),
                                    item.video_id))
    return eligible[:limit]


def ingest_reference(candidate, path_or_dict):
    """Validate observations from an authorised copy, not generated dialogue.

    Require video_id, nonempty transcript and a gapless shot list. Rows carry
    start_ms/end_ms and evidence (e.g. clip timecode or frame path). Transcript
    rows add speaker and text; shot rows add action and positions, e.g.
    {"host":"left","guest":"right"}. Explicitly label off-screen speakers.
    Distinct speakers can overlap; each speaker's cues must be ordered.
    """
    data = _read(path_or_dict)
    if data.get("video_id") != candidate.video_id:
        raise ValueError("evidence video_id mismatch")
    # API durations are often whole seconds; allow precise probe timing.
    duration = _int(data.get("duration_ms", candidate.duration_ms), "duration_ms", 1)
    if abs(duration - candidate.duration_ms) >= 1000:
        raise ValueError("duration differs by >= 1s; check source version")
    result = {"source": candidate.to_dict(), "duration_ms": duration}
    for kind in ("shots", "transcript"):
        rows = []
        previous_start = previous_end = 0
        speaker_ends = {}
        for row in _array(data, kind, required=True):
            start = _int(row.get("start_ms"), "start_ms")
            end = _int(row.get("end_ms"), "end_ms")
            if not previous_start <= start < end <= duration:
                raise ValueError(f"{kind}: unordered or out-of-bounds interval")
            clean = dict(start_ms=start, end_ms=end, evidence=_text(row.get("evidence"), "evidence"))
            if kind == "shots":
                if start != previous_end:
                    raise ValueError("shots must cover the timeline without gaps or overlaps")
                positions = _object(row.get("positions"), "positions")
                if not positions:
                    raise ValueError("positions: supply a role or explicitly mark an empty shot")
                clean["positions"] = {_text(k, "role"): _text(v, "position")
                                      for k, v in positions.items()}
                clean["action"] = _text(row.get("action"), "action")
                if "motion_required" in row:
                    if type(row["motion_required"]) is not bool:
                        raise ValueError("motion_required must be a boolean")
                    clean["motion_required"] = row["motion_required"]
                for key in ("camera", "setting", "eyeline", "audio", "framing", "reaction"):
                    if key in row:
                        clean[key] = _text(row[key], key)
            else:
                speaker = _text(row.get("speaker"), "speaker")
                if start < speaker_ends.get(speaker, 0):
                    raise ValueError("overlapping cues for the same speaker")
                if not any(s["start_ms"] < end and start < s["end_ms"]
                           and speaker in s["positions"] for s in result["shots"]):
                    raise ValueError(f"missing position for {speaker}; label off-screen if needed")
                speaker_ends[speaker] = end
                clean.update(speaker=speaker, text=_text(row.get("text"), "text"))
                if "zh" in row:
                    clean["zh"] = _text(row["zh"], "zh")
            rows.append(clean)
            previous_start, previous_end = start, end
        if kind == "shots" and previous_end != duration:
            raise ValueError("shots do not cover the ending")
        result[kind] = rows
    return result


# Official public metadata only: https://developers.google.com/youtube/v3/docs
class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # never forward a key to a redirect target


def _youtube_get(resource, **params):
    key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    if not key:
        raise ValueError("set YOUTUBE_API_KEY to fetch metadata or use a local feed")
    url = "https://youtube.googleapis.com/youtube/v3/" + resource + "?" + urlencode(params)
    request = Request(url, headers={"X-Goog-Api-Key": key})
    try:
        with build_opener(_NoRedirect).open(request, timeout=20) as response:
            return _object(json.load(response), "YouTube response")
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"YouTube {resource} failed: {getattr(exc, 'code', 'network')}") from None


def _api_duration(value):
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value)
    if not match:
        raise ValueError(f"invalid API duration: {value}")
    d, h, m, s = (int(part or 0) for part in match.groups())
    return (((d * 24 + h) * 60 + m) * 60 + s) * 1000


def fetch_youtube_feed(channels, *, pages=1):
    """Collect up to 50 uploads/page/channel; resolve @handles to canonical IDs.

    Fetching is explicit, never on import. No unbounded continuation, retries,
    downloaders or credentials in URLs. Unavailable uploads are not ranked.
    """
    _int(pages, "pages", 1)
    if isinstance(channels, str):
        channels = [channels]
    groups = {}
    for account in dict.fromkeys(channels):
        account = _text(account, "account")
        if account.startswith("@") and len(account) > 1:
            query = {"forHandle": account}
        elif re.fullmatch(r"UC[\w-]{22}", account, re.ASCII):
            query = {"id": account}
        else:
            raise ValueError("expected @handle or YouTube channel ID")
        items = _array(_youtube_get("channels", part="contentDetails", **query), "items")
        if len(items) != 1:
            raise ValueError(f"cannot resolve channel {account}")
        channel_id = items[0]["id"]
        if channel_id in groups:
            continue
        playlist = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        videos = []
        groups[channel_id] = {"channel_id": channel_id, "videos": videos}
        collected = set()
        cursor = {}
        for _ in range(pages):
            page = _youtube_get("playlistItems", part="contentDetails", playlistId=playlist,
                                maxResults=50, **cursor)
            ids = {v["contentDetails"]["videoId"] for v in _array(page, "items")} - collected
            collected.update(ids)
            if ids:
                detail = _youtube_get("videos", part="snippet,contentDetails,statistics,status",
                                      id=",".join(sorted(ids)))
                for item in _array(detail, "items"):
                    info = item["snippet"]
                    if item["id"] not in ids or info["channelId"] != channel_id:
                        raise ValueError("unexpected video returned by metadata API")
                    count = item.get("statistics", {}).get("viewCount")
                    if (item["status"]["privacyStatus"] != "public" or count is None
                            or info.get("liveBroadcastContent", "none") != "none"):
                        continue
                    duration = _api_duration(item["contentDetails"]["duration"])
                    if duration:
                        entry = SourceCandidate(channel_id, item["id"], info["title"], int(count),
                                                info["publishedAt"], duration)
                        videos.append(entry.to_dict())
            if not page.get("nextPageToken"):
                break
            cursor = {"pageToken": page["nextPageToken"]}
    if not groups:
        raise ValueError("provide at least one channel")
    return {"channels": list(groups.values())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Collect public YouTube upload metadata")
    parser.add_argument("channels", nargs="+", help="YouTube channel IDs or @handles")
    parser.add_argument("--pages", type=int, default=1, help="pages per channel, 50 uploads/page")
    args = parser.parse_args()
    print(json.dumps(fetch_youtube_feed(args.channels, pages=args.pages), ensure_ascii=False, indent=2))
