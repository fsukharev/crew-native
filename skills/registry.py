"""Inspect public text methods. No execution of skill instructions."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

BASE = Path(__file__).resolve().parent


def load_registry(root=BASE):
    cards = json.loads((root / "registry.json").read_text(encoding="utf-8"))
    paths, keys = set(), set()
    for card in cards:
        key, name = card["id"], card["name"]
        rel = card["path"]
        if not re.fullmatch(r"[a-z-]+/[a-z0-9-]+/SKILL\.md", rel):
            raise ValueError(f"{key}: invalid path")
        file = root / rel
        if file.resolve() != file or file.parent.name != name:
            raise ValueError(f"{key}: invalid location")
        if rel in paths or key in keys or name in keys or key == name:
            raise ValueError(f"{key}: duplicate entry")
        if card["mode"] != "read_only" or card["status"] != "pending_review":
            raise ValueError(f"{key}: invalid permission")
        if sha256(file.read_bytes()).hexdigest() != card["sha256"]:
            raise ValueError(f"{key}: checksum mismatch")
        paths.add(rel)
        keys.update((key, name))
    if not paths or paths != {p.relative_to(root).as_posix() for p in root.rglob("SKILL.md")}:
        raise ValueError("Registry and method files differ")
    return cards


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    show = commands.add_parser("show")
    show.add_argument("key")
    listing = commands.add_parser("list")
    listing.add_argument("--curator")
    listing.add_argument("--role")
    listing.add_argument("--query", default="")
    for cmd in (show, listing):
        cmd.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        cards = load_registry()
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    if args.command == "check":
        print(f"OK · {len(cards)} методик")
        return
    if args.command == "show":
        item = next((c for c in cards if args.key in (c["name"], c["id"])), None)
        if item is None:
            parser.error("Unknown ID or name")
        print(json.dumps(item, ensure_ascii=False, indent=2))
        return
    found = [c for c in cards if (not args.role or args.role in c["roles"])
             and (not args.curator or c["curator"] == args.curator)
             and args.query.casefold() in json.dumps(c, ensure_ascii=False).casefold()]
    if args.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
    else:
        for c in found:
            print(c["id"], c["curator"], c["path"], sep="\t")


if __name__ == "__main__":
    main()
