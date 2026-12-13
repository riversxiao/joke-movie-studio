"""Turn timestamped, evidence-linked reference observations into bounded takes."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path


def build_plan(reference: dict, control: dict) -> dict:
    source = reference["source"]
    video_id = source["video_id"]
    if not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError("invalid YouTube video ID")
    duration = reference.get("duration_ms", source["duration_ms"])
    if type(duration) is not int or not 1_000 <= duration <= 180_000:
        raise ValueError("invalid reference duration")
    approvals = control["reuse"]
    mode = approvals["mode"]
    if mode not in {"licensed-recreation", "original-adaptation"}:
        raise ValueError("unknown reproduction mode")
    evidence = approvals.get("evidence")
    approved = approvals.get("approved") is True and isinstance(evidence, str) and bool(evidence.strip())
    refs = control["cast"]
    role_ids = {role for shot in reference["shots"] for role in shot["positions"]}
    if not role_ids or role_ids - refs.keys():
        raise ValueError("every observed role needs a stable reference")
    scene = control["scene"]
    for record in [*refs.values(), scene]:
        if not isinstance(record.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", record["sha256"]):
            raise ValueError("each identity and scene reference must be SHA-256 pinned")
        if not isinstance(record.get("description"), str) or not record["description"].strip():
            raise ValueError("each identity and scene reference needs a description")
    dialogue = reference["transcript"] if mode == "licensed-recreation" else control.get("original_dialogue")
    if not isinstance(dialogue, list) or not dialogue:
        raise ValueError("supply the approved original script; do not copy an uncleared transcript")
    end = 0
    for cue in dialogue:
        start, stop = cue["start_ms"], cue["end_ms"]
        if type(start) is not int or type(stop) is not int or not end <= start < stop <= duration:
            raise ValueError("dialogue cues must be ordered, non-overlapping, and in range")
        if not isinstance(cue.get("text"), str) or not cue["text"].strip() or cue.get("speaker") not in refs:
            raise ValueError("dialogue must have a line and a known speaker")
        end = stop
    if mode == "original-adaptation":
        normalize = lambda t: " ".join(re.findall(r"\w+", t.casefold()))
        original = {normalize(c["text"]) for c in reference["transcript"] if len(c["text"].split()) >= 4}
        if any(normalize(c["text"]) in original for c in dialogue):
            raise ValueError("original adaptation repeats a substantial exact reference cue")
    # Prefer cuts near 10 seconds, on shot boundaries when available, never mid-line.
    shot_breaks = {s["start_ms"] for s in reference["shots"]} | {s["end_ms"] for s in reference["shots"]}
    forced = {right["start_ms"] for left,right in zip(reference["shots"],reference["shots"][1:])
              if (left.get("motion_required") is True) != (right.get("motion_required") is True)}
    if any(c["start_ms"] < n < c["end_ms"] for c in dialogue for n in forced):
        raise ValueError("an action boundary splits dialogue; separate or retime the cue before generation")
    candidates = sorted({0, duration, *shot_breaks, *range(250, duration, 250),
                         *(c[k] for c in dialogue for k in ("start_ms", "end_ms"))})
    candidates = [n for n in candidates if 0 <= n <= duration
                  and not any(c["start_ms"] < n < c["end_ms"] for c in dialogue)]
    best = {0: ((0, 0, 0), [])}
    for right in candidates[1:]:
        options = []
        for left in reversed(candidates[:candidates.index(right)]):
            length = right - left
            if length > 10_000:
                break
            min_take = 500 if left in forced or right in forced else 2_000
            if (length < min(duration, min_take) or left not in best
                    or any(left < n < right for n in forced)):
                continue
            score, path = best[left]
            # First minimize take count, then prefer actual scene transitions, then balance lengths.
            cost = (score[0] + 1, score[1] + int(right != duration and right not in shot_breaks),
                    score[2] + (10_000 - length) ** 2)
            options.append((cost, path + [(left, right)]))
        if options:
            best[right] = min(options)
    if duration not in best:
        raise ValueError("no cuts preserve all lines at <=10 s; edit/retime the production script")
    cast_bytes = json.dumps(refs, sort_keys=True, ensure_ascii=False).encode("utf-8")
    takes = []
    for i, (left, right) in enumerate(best[duration][1], 1):
        scenes = [{"start_ms": max(left, s["start_ms"]) - left,
                   "end_ms": min(right, s["end_ms"]) - left, "positions": s["positions"],
                   "action": s["action"], "evidence": s["evidence"],
                   **{k: s[k] for k in ("framing", "eyeline", "camera", "reaction", "setting", "audio", "motion_required") if k in s}}
                  for s in reference["shots"] if s["start_ms"] < right and s["end_ms"] > left]
        if not scenes:
            raise ValueError("missing shot evidence for a planned take")
        lines = [{**c, "start_ms": c["start_ms"] - left, "end_ms": c["end_ms"] - left}
                 for c in dialogue if left <= c["start_ms"] and c["end_ms"] <= right]
        takes.append({"take_id": f"{video_id}-{i:02d}", "source_start_ms": left, "source_end_ms": right,
                      "seconds": max(3, math.ceil((right-left)/1000)), "blocking": scenes,
                      "motion_required": any(s.get("motion_required") is True for s in scenes),
                      "dialogue": lines if approved else []})
    return {"version": 1, "video_id": video_id, "mode": mode, "ready": approved,
            "reason": None if approved else "missing verified reuse or adaptation authorization",
            "cast_sha256": hashlib.sha256(cast_bytes).hexdigest(), "scene_sha256": scene["sha256"],
            "cast": refs, "scene": scene, "takes": takes,
            "generation_rules": [
                "Use the same approved face, wardrobe and anchor frame across every take.",
                "Write the prompt from the blocking and approved lines; do not improvise additional dialogue.",
                "No subtitles in generated video; align English and Chinese after checking the actual audio.",
                "Record provider quote and job ID before/after submission. Never retry an uncertain submission.",
                "Accept only if identity, setting, line delivery, speaker and lip sync pass on actual footage.",
            ]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("reference", type=Path)
    ap.add_argument("control", type=Path)
    a = ap.parse_args()
    result = build_plan(json.loads(a.reference.read_text(encoding="utf-8")),
                        json.loads(a.control.read_text(encoding="utf-8")))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
