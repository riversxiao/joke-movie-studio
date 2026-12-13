"""Local, review-bound portrait finishing. No provider SDK, network or publishing."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

FONT = "Noto Sans CJK SC"
CHECKS = ("identity", "scene", "dialogue", "lip_sync")
SHA = re.compile(r"[a-f0-9]{64}")
HAN = re.compile(r"[\u3400-\u9fff]")


def require(ok, error):
    if not ok:
        raise ValueError(error)


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def sha256(path):
    result = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            result.update(block)
    return result.hexdigest()


def local(root, name):
    require(isinstance(name, str) and name and not re.search(r"[:\\\x00-\x1f]", name),
            "expected local file name")
    path = Path(name)
    require(not path.is_absolute() and ".." not in path.parts, "path outside manifest")
    full = root / path
    require(full.resolve() == full, "symlinks not allowed")
    return full


def validate_cues(cues, duration, silent):
    require(isinstance(cues, list) and bool(cues) != silent,
            "spoken clips require cues; silent clips require []")
    previous = 0
    for cue in cues:
        require(isinstance(cue, dict), "invalid cue")
        start, end = cue["start_ms"], cue["end_ms"]
        require(type(start) is type(end) is int and previous <= start <= end - 100
                and end <= duration, "invalid, overlapping or off-cut cues")
        previous = end
        for key, language, size in (("zh", HAN, 24), ("en", re.compile("[A-Za-z]"), 54)):
            text = cue[key]
            require(isinstance(text, str) and language.search(text) and len(text) <= size
                    and text == text.strip() and text.isprintable()
                    and not re.search(r"[{}<>\\]", text),
                    f"missing, unsafe or long {key} caption; split long lines")
        require(max(map(len, cue["en"].split())) <= 20, "split long English tokens")
        if "word_starts_ms" in cue:
            starts = cue["word_starts_ms"]
            require(isinstance(starts, list) and len(starts) == len(cue["en"].split())
                    and starts[0] == start and all(type(t) is int for t in starts)
                    and all(y - x >= 10 for x, y in zip(starts, starts[1:] + [end])),
                    "word starts must match English words and fit cue")


def plan(manifest, hashes_only=False):
    path = Path(manifest).resolve(strict=True)
    data = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(data, dict) and type(data.get("version")) is int
            and data["version"] == 1, "expected version 1")
    episode = data["episode_id"]
    require(isinstance(episode, str) and episode.strip(), "missing episode_id")
    locks = {key: data[key] for key in ("cast_sha256", "scene_sha256")}
    require(all(isinstance(v, str) and SHA.fullmatch(v) for v in locks.values()),
            "invalid cast/scene hashes")
    output = local(path.parent, data["output"])
    require(output.suffix == ".mp4", "output must end in .mp4")
    clips = data["clips"]
    require(isinstance(clips, list) and 0 < len(clips) <= 60, "expected 1-60 clips")
    timeline, edits, elapsed = [], [], 0
    for i, clip in enumerate(clips):
        require(isinstance(clip, dict), "invalid clip")
        require(all(clip.get(k, v) == v for k, v in locks.items()), "cast/scene drift")
        source = local(path.parent, clip["file"])
        require(source != output and source.suffix.lower() in (".mov", ".mp4")
                and source.is_file() and source.stat().st_size, "invalid media file")
        a, b = clip["in_ms"], clip["out_ms"]
        require(type(a) is type(b) is int and 0 <= a <= b - 100 and b <= 3_600_000,
                "invalid cut in/out")
        silent = clip.get("silent", False)
        require(type(silent) is bool, "invalid silent flag")
        cues = clip["cues"]
        validate_cues(cues, b - a, silent)
        media = sha256(source)
        scope = dict(episode_id=episode, index=i, timeline_ms=elapsed, in_ms=a, out_ms=b,
                     silent=silent, media_sha256=media, **locks)
        cue_hash = digest(dict(scope, cues=cues))
        if not hashes_only:
            qa = clip.get("qa")
            require(isinstance(qa, dict) and qa.get("status") == "pass"
                    and isinstance(qa.get("checks"), dict)
                    and all(qa["checks"].get(k) is True for k in CHECKS),
                    f"clip {i}: identity, scene, dialogue and lip sync must pass")
            require(clip.get("media_sha256") == qa.get("media_sha256") == media
                    and qa.get("cue_sha256") == cue_hash, f"clip {i}: stale review")
        edits.append(dict(file=clip["file"], cue_sha256=cue_hash, **scope))
        for cue in cues:
            timed = dict(cue, start_ms=elapsed + cue["start_ms"], end_ms=elapsed + cue["end_ms"])
            if "word_starts_ms" in cue:
                timed["word_starts_ms"] = [elapsed + t for t in cue["word_starts_ms"]]
            timeline.append(timed)
        elapsed += b - a
    require(elapsed <= 600_000 and timeline, "expected subtitled episode up to 10 minutes")
    return dict(version=1, episode_id=episode, output=data["output"], clips=edits,
                manifest_sha256=digest(data), cues=timeline, duration_ms=elapsed, **locks)


def stamp(ms, ass=False):
    unit = 100 if ass else 1000
    seconds, frac = divmod((ms + 5) // 10 if ass else ms, unit)
    minutes, sec = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    if ass:
        return f"{hour}:{minute:02}:{sec:02}.{frac:02}"
    return f"{hour:02}:{minute:02}:{sec:02},{frac:03}"


def wrap_zh(text):
    # Native ASS line breaking may ignore Han characters without spaces.
    if len(text) <= 14:
        return text
    punctuation = "。！？，、；：…」”）"
    def penalty(i):
        return (text[i] in punctuation or text[i-1] in "「“（",
                abs(2 * i - len(text)) - 6 * (text[i-1] in punctuation))
    cut = min(range(len(text) - 14, 15), key=penalty)
    return text[:cut].rstrip() + r"\N" + text[cut:].lstrip()


def captions(cues):
    ass = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280
WrapStyle: 0
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: ZH,{FONT},55,&H00FFFFFF,&H00FFFFFF,&H00110C0B,&H88000000,-1,0,0,0,100,100,0,0,1,3,1,2,66,66,362,1
Style: EN,{FONT},39,&H005CDAFF,&H00FFFFFF,&H00110C0B,&H88000000,-1,0,0,0,100,100,0,0,1,2.5,1,8,66,66,922,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    srt = []
    for n, cue in enumerate(cues, 1):
        a, b, zh, en = (cue[k] for k in ("start_ms", "end_ms", "zh", "en"))
        srt.append(f"{n}\n{stamp(a)} --> {stamp(b)}\n{zh}\n{en}\n\n")
        if "word_starts_ms" in cue:
            starts = cue["word_starts_ms"]
            times = [(t + 5) // 10 for t in starts] + [(b + 5) // 10]
            en = " ".join(f"{{\\k{times[j + 1] - times[j]}}}{word}"
                          for j, word in enumerate(en.split()))
        for style, text in (("ZH", wrap_zh(zh)), ("EN", en)):
            ass += f"Dialogue: 0,{stamp(a, True)},{stamp(b, True)},{style},,0,0,0,,{text}\n"
    return ass, "".join(srt)


def command(args, cwd):
    result = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=1800)
    require(not result.returncode, f"{args[0]}: {result.stderr[-800:]}")
    return result.stdout


def probe(name, cwd):
    meta = json.loads(command(["ffprobe", "-v", "error", "-protocol_whitelist", "file",
                               "-f", "mov", "-show_entries", "stream=codec_type,duration,"
                               "start_time,width,height", "-of", "json", name], cwd))
    durations, starts = {}, []
    for stream in meta["streams"]:
        kind = stream["codec_type"]
        if kind in ("video", "audio") and kind not in durations:
            duration = float(stream["duration"]) * 1000
            require(math.isfinite(duration) and duration > 0, "unknown stream duration")
            durations[kind] = duration
            starts.append(float(stream.get("start_time", 0)))
    require(len(durations) == 2 and all(abs(t) < .04 for t in starts),
            "need video and audio with near-zero timestamps")
    return durations


def graph(edits):
    stages = []
    for i, cut in enumerate(edits):
        start, end, offset = cut["in_ms"], cut["out_ms"], cut["timeline_ms"]
        frames = ((offset + end - start) * 30 + 500) // 1000 - (offset * 30 + 500) // 1000
        stages.extend([
            f"[{i}:v]trim=start={start/1000:.3f}:end={end/1000:.3f},setpts=PTS-STARTPTS,"
            "fps=30,scale=720:1280:force_original_aspect_ratio=decrease:force_divisible_by=2,"
            "pad=720:1280:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,"
            f"tpad=stop_mode=clone:stop=2,trim=end_frame={frames}[v{i}]",
            f"[{i}:a]aresample=48000,atrim=start_sample={48*start}:end_sample={48*end},"
            f"asetpts=PTS-STARTPTS,aformat=channel_layouts=stereo[a{i}]"
        ])
    count = len(edits)
    for kind, flags, target in (("v", "v=1:a=0", ",ass=burn.ass[v]"),
                                ("a", "v=0:a=1", "[a]")):
        inputs = "".join(f"[{kind}{i}]" for i in range(count))
        stages.append(f"{inputs}concat=n={count}:{flags}{target}")
    return ";".join(stages)


def render(manifest):
    root = Path(manifest).resolve().parent
    job = plan(manifest)
    output = local(root, job["output"])
    files = {suffix: output.with_suffix(suffix)
             for suffix in (".mp4", ".ass", ".srt", ".receipt.json")}
    require(not any(os.path.lexists(p) for p in files.values()), "refusing to overwrite")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        require(FONT in command(["fc-match", "-f", "%{family}", FONT], work),
                f"install {FONT} before rendering")
        args = ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-filter_complex_threads", "2"]
        for i, cut in enumerate(job["clips"]):
            name = f"take{i}.mp4"
            shutil.copyfile(local(root, cut["file"]), work / name)
            require(sha256(work / name) == cut["media_sha256"], "source changed after review")
            durations = probe(name, work)
            require(min(durations.values()) + .5 >= cut["out_ms"], "cut exceeds media")
            args.extend(["-protocol_whitelist", "file", "-f", "mov", "-i", name])
        ass, srt = captions(job["cues"])
        (work / "burn.ass").write_text(ass, encoding="utf-8")
        (work / "burn.srt").write_text(srt, encoding="utf-8")
        command(args + ["-filter_complex", graph(job["clips"]), "-map", "[v]", "-map", "[a]",
                        "-map_metadata", "-1", "-c:v", "libx264", "-crf", "17", "-preset",
                        "medium", "-threads", "4", "-c:a", "aac", "-b:a", "192k",
                        "-movflags", "+faststart", "burn.mp4"], work)
        actual = probe("burn.mp4", work)
        require(all(abs(d - job["duration_ms"]) <= 40 for d in actual.values()),
                "rendered duration failed QC")
        job["stream_ms"] = actual
        job["artifacts"] = {p.name: sha256(work / ("burn" + ext))
                            for ext, p in files.items() if ext != ".receipt.json"}
        (work / "burn.receipt.json").write_text(json.dumps(job, ensure_ascii=False, indent=2)
                                                + "\n", encoding="utf-8")
        written = []
        try:
            for ext, dest in files.items():
                os.link(work / ("burn" + ext), dest)
                written.append(dest)
        except OSError:
            for dest in written:
                dest.unlink(missing_ok=True)
            raise
    return job


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest")
    mode = parser.add_mutually_exclusive_group(required=True)
    for flag in ("--hashes", "--dry-run", "--render"):
        mode.add_argument(flag, action="store_true")
    args = parser.parse_args()
    try:
        job = render(args.manifest) if args.render else plan(args.manifest, args.hashes)
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))
    print(json.dumps(job, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
