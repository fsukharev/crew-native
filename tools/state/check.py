"""Check local Crew task records without modifying them. See tools/state/README.md."""

import argparse
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit


ID = r"[A-Z][A-Z0-9]*(?:-[A-Za-z0-9]+)+"
STAGE = re.compile(r"\b(PLANNED|READY|IN_PROGRESS|IN_REVIEW|IN_ACCEPTANCE|DONE|CANCELLED|FAILED)\b")
CLOSED = {"DONE", "CANCELLED", "FAILED"}
LINK = re.compile(r"\[([^\]\n]*)\]\((<[^>\n]+>|(?:[^()\n]|\([^()\n]*\))*)\)")
SECTION = re.compile(r"^##[ \t]+(.+?)\s*$")


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path.name}: expected a regular file without symlinks")
    return path.read_bytes().decode("utf-8")


def plain(line):
    return LINK.sub(r"\1", line).replace("**", "").replace("`", "").strip()


def registry(text, report):
    ids = set()
    for number, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("|"):
            continue
        task = plain(line.strip().strip("|").split("|", 1)[0])
        if re.fullmatch(ID, task):
            if task in ids:
                report.errors.append(f"duplicate-id {task} TASKS.md:{number}")
            ids.add(task)
    return ids


def journal(text, ids, report):
    """Use the last explicit task status in append order, including reopenings."""
    owners, latest = {}, {}
    tail = None
    awaiting_header = False
    ordered = sorted(ids, key=len, reverse=True)
    for number, line in enumerate(text.splitlines(), 1):
        if heading := SECTION.match(line):
            tail = heading[1].casefold()
            if tail in owners:
                report.errors.append(f"duplicate-log LOG.md:{number}#{tail}")
            owners[tail] = [key for key in ordered
                            if tail == key.casefold() or tail.startswith(key.casefold() + "-")][:1]
            awaiting_header = True
        elif tail and awaiting_header and line.strip():
            awaiting_header = False
            header = plain(line).split(". ", 1)[0].rstrip(".")
            fields = [part.strip() for part in header.split("·")]
            if len(fields) > 1 and re.fullmatch(rf"{ID}(?:,\s*{ID})*", fields[1]):
                owners[tail] = re.findall(ID, fields[1])
            stages = STAGE.findall(header)
            if not stages and "Выполнено" in fields:
                stages = ["DONE"]
            if stages:
                for key in owners[tail]:
                    latest[key] = (stages[-1], f"LOG.md#{tail}")
    for anchor, keys in owners.items():
        if not keys:
            report.errors.append(f"unregistered-log LOG.md#{anchor}")
        for key in keys:
            if key not in ids:
                report.errors.append(f"unregistered-log {key} LOG.md#{anchor}")
    return owners, latest, tail


def active_tasks(text, report):
    active = set()
    found = reading = False
    for line in text.splitlines():
        if heading := SECTION.match(line):
            reading = heading[1].casefold() in {"in progress", "в работе"}
            found |= reading
        elif reading:
            lead = plain(line).lstrip(" -*").split(". ", 1)[0]
            if start := re.match(rf"{ID}(?:\s*[,·]\s*{ID})*", lead):
                active.update(re.findall(ID, start[0]))
    if not found:
        report.errors.append("missing-section NOW.md (## In progress)")
    return active


def destination(root, address):
    """Classify external targets before probing the filesystem. Never follow symlinks."""
    url = urlsplit(address)
    if url.scheme or url.netloc:
        return None
    path = Path(unquote(url.path))
    if path.is_absolute():
        if not path.is_relative_to(root):
            return None
        path = path.relative_to(root)
    local = root
    for part in path.parts:
        if part == "..":
            if local == root:
                return None
            local = local.parent
        else:
            local /= part
            if local.is_symlink():
                return None
    return local, unquote(url.fragment).casefold()


def check_links(root, file, text, ids, owners, tail, report):
    preamble = True
    pointer = None
    for number, line in enumerate(text.splitlines(), 1):
        if SECTION.match(line):
            preamble = False
        source = f"{file}:{number}"
        for label, address in LINK.findall(line):
            try:
                target = destination(root, address.strip().strip("<>"))
            except ValueError:
                report.errors.append(f"invalid-link {source}")
                continue
            if target is None:
                report.notes.append(f"unchecked-link {source} (external or symlink)")
                continue
            local, anchor = target
            name = local.relative_to(root).as_posix()
            parts = local.relative_to(root).parts
            if len(parts) > 1 and parts[0] == "tasks" and re.fullmatch(ID, parts[1]) and parts[1] not in ids:
                report.errors.append(f"unregistered-link {parts[1]} {source}")
            if name == "LOG.md" and anchor:
                if preamble and pointer is None:
                    pointer = anchor
                if anchor not in owners:
                    report.errors.append(f"broken-anchor {source} LOG.md#{anchor}")
                elif re.fullmatch(ID, label) and label.casefold() != anchor and label not in owners[anchor]:
                    report.errors.append(f"wrong-target {label} {source} LOG.md#{anchor}")
            elif local.name == "plan.yaml":
                if not local.is_file():
                    report.errors.append(f"missing-plan {source} {name}")
                row = re.match(rf"^\s*\|\s*({ID})\s*\|", line)
                if (file == "TASKS.md" and row and label.casefold() in {"plan", "план"}
                        and local.parent.parent == root / "tasks"
                        and local.parent.name != row[1]):
                    report.errors.append(f"wrong-plan {row[1]} {source} {name}")
            elif not local.exists():
                report.errors.append(f"missing-file {source} {name}")
            if re.fullmatch(ID, label) and label not in ids and label.casefold() != anchor:
                report.errors.append(f"unregistered-link {label} {source}")
    if file == "NOW.md" and tail and pointer != tail:
        report.errors.append(f"stale-pointer NOW.md expected LOG.md#{tail}")


def plan_paths(folder, report):
    # Walk explicitly so directory symlinks never lead to reads outside the installation.
    if folder.is_symlink():
        report.notes.append(f"unchecked-link {folder.name} (symlink)")
    elif folder.exists():
        for item in sorted(folder.iterdir()):
            if item.is_symlink():
                report.notes.append(f"unchecked-link {item.name} (symlink)")
            elif item.is_dir():
                yield from plan_paths(item, report)
            elif item.name == "plan.yaml":
                yield item


def check_plans(root, ids, latest, report):
    plans = {}
    paths = list(plan_paths(root / "tasks", report))
    if not paths:
        return plans
    try:
        import yaml
    except ImportError:
        raise ValueError("Checking plan.yaml requires PyYAML 6. See tools/state/README.md.") from None

    class PlanLoader(yaml.SafeLoader):
        def construct_document(self, node):
            if isinstance(node, yaml.MappingNode):
                keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
                if len(keys) != len(set(keys)):
                    raise yaml.YAMLError("duplicate plan field")
            return super().construct_document(node)

    for path in paths:
        name = path.relative_to(root).as_posix()
        contents = read(path)
        try:
            plan = yaml.load(contents, Loader=PlanLoader)
        except Exception:
            # Explicit YAML tags can raise native exceptions containing plan values.
            report.errors.append(f"invalid-yaml {name}")
            continue
        if not isinstance(plan, dict):
            report.errors.append(f"invalid-plan {name}")
            continue
        key = plan.get("task_id")
        if not isinstance(key, str) or key not in ids:
            report.errors.append(f"unregistered-plan {name}")
            continue
        if path.parent.parent == root / "tasks" and path.parent.name != key:
            report.errors.append(f"wrong-folder {key} {name}")
        if key in plans:
            report.errors.append(f"duplicate-plan {key} {name}")
        # The public template assigns stages to individual work items independently.
        stage = plan.get("status")
        plans[key] = (stage, name)
        if stage is None:
            report.notes.append(f"no-global-stage {key} {name}")
        elif not isinstance(stage, str) or not STAGE.fullmatch(stage):
            report.errors.append(f"invalid-status {key} {name}")
        elif key in latest and latest[key][0] != stage:
            value, source = latest[key]
            report.errors.append(f"plan-log {key} {name}={stage} {source}={value}")
    return plans


def inspect(root):
    root = root.resolve()
    report = Report()
    now, log, tasks = (read(root / name) for name in ("NOW.md", "LOG.md", "TASKS.md"))
    if len(now.encode("utf-8")) > 2000:
        report.errors.append("oversize NOW.md > 2000 bytes")
    ids = registry(tasks, report)
    owners, latest, tail = journal(log, ids, report)
    active = active_tasks(now, report)
    for file, text in (("NOW.md", now), ("TASKS.md", tasks)):
        check_links(root, file, text, ids, owners, tail, report)
    plans = check_plans(root, ids, latest, report)
    for key in sorted(active):
        if key not in ids:
            report.errors.append(f"unregistered-active {key} NOW.md")
        stage, source = latest.get(key, plans.get(key, (None, None)))
        if isinstance(stage, str) and stage in CLOSED:
            report.errors.append(f"closed-active {key} NOW.md {source}={stage}")
    report.notes.append(f"{len(ids)} IDs, {len(owners)} log entries, {len(plans)} plans, {len(active)} active IDs")
    return report


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        report = inspect(Path(__file__).resolve().parents[2])
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Input error: {exc}", file=sys.stderr)
        return 2
    for note in report.notes:
        print("INFO", note)
    for error in report.errors:
        print("ERROR", error)
    return int(bool(report.errors))


if __name__ == "__main__":
    sys.exit(main())
