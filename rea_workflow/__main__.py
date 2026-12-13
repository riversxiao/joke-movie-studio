"""REA workflow CLI. No paid API or website interaction."""
import argparse
import json
from pathlib import Path

from .direct import build_plan
from .sources import ingest_reference, load_feed, select_viral


def data(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main():
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)
    p = sub.add_parser("shortlist", help="rank saved metadata; exclude processed IDs")
    p.add_argument("feed")
    p.add_argument("--seen", help="JSON array of completed, reserved or unknown-outcome video IDs")
    p.add_argument("--min-views", type=int, default=100_000)
    p.add_argument("--min-lift", type=float, default=2)
    p.add_argument("--limit", type=int)
    q = sub.add_parser("plan", help="validate timestamped evidence, then prepare a plan")
    q.add_argument("feed")
    q.add_argument("video_id")
    q.add_argument("evidence")
    q.add_argument("control")
    a = root.parse_args()
    if a.command == "shortlist":
        seen = data(a.seen) if a.seen else []
        if not isinstance(seen, list) or any(not isinstance(i, str) for i in seen):
            root.error("seen must be a JSON array of video IDs")
        out = [c.to_dict() for c in select_viral(load_feed(a.feed), seen=seen, min_views=a.min_views,
                                                min_lift=a.min_lift, limit=a.limit)]
    else:
        record = next((c for c in load_feed(a.feed) if c.video_id == a.video_id), None)
        if record is None:
            root.error("video ID absent from metadata")
        out = build_plan(ingest_reference(record, a.evidence), data(a.control))
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
