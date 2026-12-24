"""Summarize usage, measure overlapping activity and compare charges with a task plan."""

import argparse
import fcntl
import json
import os
import stat
import sys
from collections import defaultdict
from contextlib import contextmanager
from datetime import timedelta, timezone
from fnmatch import fnmatchcase
from pathlib import Path

if __package__:
    from . import usage
else:
    import usage


@contextmanager
def directory(path):
    """Open each component starting from / or the trusted working directory."""
    if ".." in path.parts:
        raise ValueError("Parent traversal (..) is not allowed")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor or ".", flags)
    try:
        for part in path.parts[1:] if path.anchor else path.parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def regular(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Expected a regular file with one hard link")
        with os.fdopen(fd, encoding="utf-8", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def unique(pairs):
    result = {}
    for key, value in pairs:
        if not isinstance(key, str) or key in result:
            raise ValueError("Expected unique string keys")
        result[key] = value
    return result


def text(value):
    return isinstance(value, str) and bool(value.strip())


def read_rows(stream, code, name, records):
    for number, line in enumerate(stream, 1):
        try:
            raw = json.loads(line, object_pairs_hook=unique)
            if not isinstance(raw, dict) or raw.get("avatar") != code:
                raise ValueError("Role code does not match its directory")
            try:
                row = usage.normalize(raw)
            except ValueError as exc:
                # datetime.fromisoformat embeds the rejected field in the error.
                raise ValueError("Invalid record fields or timestamp") from exc
            if usage.month(row) != Path(name).stem:
                raise ValueError("UTC month does not match filename")
            if records.setdefault(row["usage_id"], row) != row:
                raise ValueError("Conflicting usage_id")
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{code}/{name}, line {number}: {exc}") from exc


def load(root):
    records = {}
    with directory(root) as parent:
        fcntl.flock(parent, fcntl.LOCK_SH)
        for code in sorted(os.listdir(parent)):
            mode = os.stat(code, dir_fd=parent, follow_symlinks=False).st_mode
            if stat.S_ISLNK(mode):
                raise ValueError("Symlink in the ledger directory")
            if not stat.S_ISDIR(mode):
                continue
            fd = os.open(
                code, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
            try:
                for name in sorted(os.listdir(fd)):
                    if not fnmatchcase(name, "????-??.jsonl"):
                        continue
                    if code not in usage.AVATARS:
                        raise ValueError("Unknown role code in the ledger")
                    with regular(fd, name) as stream:
                        read_rows(stream, code, name, records)
            finally:
                os.close(fd)
    return list(records.values())


def read_plan(path):
    with directory(path.parent) as parent, regular(parent, path.name) as stream:
        if path.suffix.lower() == ".json":
            return json.load(stream, object_pairs_hook=unique)
        try:
            import yaml
        except ImportError as exc:
            raise ValueError("YAML plans require PyYAML. A .json plan also works.") from exc

        class PlanLoader(yaml.SafeLoader):
            def construct_mapping(self, node, deep=False):
                return unique(self.construct_pairs(node, deep))

        try:
            return yaml.load(stream, Loader=PlanLoader)
        except Exception:
            # PyYAML constructors also raise built-in errors containing plan values.
            raise ValueError("Invalid YAML plan") from None


def expected_runs(args):
    if not args.plan:
        return None
    if not args.task:
        raise ValueError("--plan requires --task")
    plan = read_plan(args.plan)
    if (
        not isinstance(plan, dict)
        or plan.get("task_id") != args.task
        or plan.get("project_id") != args.project
    ):
        raise ValueError("Plan project_id or task_id differs from the filter")
    refs = plan.get("runs")
    if not isinstance(refs, list):
        raise ValueError("The plan must include an explicit runs list")
    result = []
    for ref in refs:
        if not isinstance(ref, dict):
            raise ValueError("Each item in runs must be an object")
        keys = {k: ref.get(k) for k in ("harness", "run_id", "reservation_id")}
        if (
            any(v is not None and not text(v) for v in keys.values())
            or not (keys["reservation_id"] or keys["run_id"])
            or (keys["run_id"] and not keys["harness"])
            or ref.get("project_id", args.project) != args.project
        ):
            raise ValueError("Expected reservation_id or both harness and run_id for the selected project")
        if ref.get("state") == "released" or ref.get("result_status") == "released":
            continue
        result.append({"project_id": args.project, **keys})
    return result


def timing(rows):
    intervals = []
    missing = 0
    for row in rows:
        if row["result_status"] == "released":
            continue
        if row["finished_at"] is None:
            missing += 1
            continue
        intervals.append(
            tuple(
                usage.instant(row[k]).astimezone(timezone.utc)
                for k in ("started_at", "finished_at")
            )
        )
    result = {
        "intervals": len(intervals),
        "rows_without_finish": missing,
        "active_seconds": None,
        "elapsed_seconds": None,
        "interval_seconds": None,
    }
    if intervals:
        intervals.sort()
        start = end = intervals[0][0]
        active = total = timedelta()
        for left, right in intervals:
            total += right - left
            if right > end:
                active += right - max(left, end)
                end = right
        result.update(
            active_seconds=active.total_seconds(),
            elapsed_seconds=(end - start).total_seconds(),
            interval_seconds=total.total_seconds(),
        )
    return result


def identity(row, links):
    if row["run_id"]:
        return ("run", row["harness"], row["run_id"])
    if row["reservation_id"]:
        slot = (row["project_id"], row["reservation_id"])
        if slot in links:
            return ("run", *links[slot])
        return ("reservation", *slot)
    return ("unlinked", row["usage_id"])


def reference(key):
    if key[0] == "run":
        return {"harness": key[1], "run_id": key[2]}
    return {"reservation_id": key[2]}


def summary(records, project, task, expected):
    # Plan references may reconcile a charge but cannot establish a recorded run.
    combined = records + (expected or [])
    try:
        links = usage.reservation_runs(records)
        all_links = usage.reservation_runs(combined)
    except ValueError as exc:
        raise ValueError("A reservation links to different runs") from exc
    environments = {}
    for row in combined:
        if row["reservation_id"] and row["harness"]:
            slot = (row["project_id"], row["reservation_id"])
            if environments.setdefault(slot, row["harness"]) != row["harness"]:
                raise ValueError("A reservation refers to different harnesses")
    slots = {}
    for (owner, slot), run in all_links.items():
        if slots.setdefault((owner, run), slot) != slot:
            raise ValueError("Multiple reservations refer to one run")
    rows = []
    grouped = defaultdict(list)
    for row in records:
        key = identity(row, links)
        if row["project_id"] != project or (
            task is not None and task not in (row["task_id"], row["parent_task_id"])
        ):
            continue
        if row["result_status"] == "closed_unknown" and key[0] == "run":
            row = {**row, "run_id": key[2]}
        rows.append(row)
        grouped[key].append(row)
    result = {
        "project_id": project,
        "task_id": task,
        **usage.totals(rows),
        "time": timing(rows),
    }
    for label, field in (
        ("avatars", "avatar"),
        ("activities", "activity"),
        ("tasks", "task_id"),
    ):
        groups = defaultdict(list)
        for row in rows:
            groups[row[field]].append(row)
        result[label] = {
            name: usage.totals(group) for name, group in sorted(groups.items())
        }

    result["runs"] = []
    charged = set()
    for key, group in sorted(grouped.items()):
        if key[0] == "unlinked":
            continue
        detail = {
            **reference(key),
            **usage.totals(group),
            "time": timing(group),
            "usage_ids": sorted(row["usage_id"] for row in group),
        }
        if key[0] == "run":
            slot = slots.get((project, key[1:]))
            detail["reservation_id"] = slot if (project, slot) in links else None
        if detail["charged_runs"]:
            charged.add(key)
        result["runs"].append(detail)
    result["unlinked_usage_ids"] = sorted(k[1] for k in grouped if k[0] == "unlinked")
    result["charged_without_total"] = sum(
        run["charged_runs"] and run["rows_without_total"] == run["records"]
        for run in result["runs"]
    )
    result["reconciliation"] = None
    if expected is not None:
        planned = {identity(row, all_links) for row in expected}
        compared = {
            ("run", *all_links[key[1:]])
            if key[0] == "reservation" and key[1:] in all_links
            else key
            for key in charged
        }
        if len(compared) != len(charged):
            raise ValueError("The ledger must link a reservation and run before combining two charges")

        result["reconciliation"] = {
            "expected": len(planned),
            "matched": len(planned & compared),
            "missing": [reference(k) for k in sorted(planned - compared)],
            "unexpected": [reference(k) for k in sorted(compared - planned)],
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2] / ".local" / "usage",
                        help="ledger directory (default: .local/usage)")
    parser.add_argument("--project", required=True)
    parser.add_argument("--task")
    parser.add_argument("--plan", type=Path, help="compare expected runs in a JSON or YAML task plan")
    args = parser.parse_args()
    try:
        expected = expected_runs(args)
        result = summary(load(args.root), args.project, args.task, expected)
        print(json.dumps(result))
    except (ValueError, OSError, OverflowError, RecursionError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
