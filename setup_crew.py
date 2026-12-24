"""Initialize local Crew state and manage language preferences."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
ROLES = "cto analyst architect developer qa security devops".split()
SECTIONS = {
    "projects": "Projects", "feedback": "Owner decisions",
    "lessons": "Lessons", "bitter_lessons": "Costly mistakes",
    "reference": "Reference", "archive": "Archive",
}
QUESTIONS = {
    "communication": ("Which language should we use to communicate with you?",
                      "На каком языке нам с вами общаться?"),
    "memory": ("Which language should avatars use for personal memory?",
               "На каком языке аватарам вести личную память?"),
    "journals": ("Which language should we use for journals?", "На каком языке вести журналы?"),
}


def scaffold():
    yield "NOW.md", "# Current state\n\n## In progress\n"
    yield "LOG.md", "# Log\n"
    yield "TASKS.md", "# Task registry\n\n| ID | Project | Task | Materials |\n|---|---|---|---|\n"
    yield ".local/needs.md", "# Skill needs\n"
    for role in ROLES:
        yield f"avatars/{role}/journal/TASKS.md", (
            "# Role journal\n\n| ID | Date | Result | Verification |\n|---|---|---|---|\n")
        index = "# Memory map\n\n"
        for key, title in SECTIONS.items():
            yield f"avatars/{role}/memory/{key}/README.md", f"# {title}\n"
            index += f"- [{title}]({key}/README.md)\n"
        yield f"avatars/{role}/memory/MEMORY.md", index


def check_path(path):
    if path.resolve() != path or path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Invalid path or symlink — {path}")


def initialize(root):
    files = list(scaffold())
    # Reject redirected paths before making any changes.
    for name, _ in files:
        check_path(root / name)
    created = 0
    for name, content in files:
        path = root / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as target:
                target.write(content)
        except FileExistsError:
            continue
        created += 1
    return created


def language_code(value):
    if isinstance(value, str):
        code = value.strip().lower()
        if code in ("english", "английский"):
            return "en"
        if code in ("russian", "русский"):
            return "ru"
        if re.fullmatch(r"[a-z]{2,3}(-[a-z0-9]{2,8})*", code):
            return code
    raise ValueError("Use a language code such as en, ru, fr or pt-BR.")


def unique_settings_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in settings. Check .local/settings.json.")
    return result


def read_settings(path):
    check_path(path)
    data = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_settings_keys)
    if not isinstance(data, dict) or not isinstance(data.setdefault("languages", {}), dict):
        raise ValueError("Expected a settings object with a languages object.")
    for key in QUESTIONS:
        if key in data["languages"]:
            data["languages"][key] = language_code(data["languages"][key])
    return data


def update_languages(path, changes, *, previous=None):
    # Lock the directory across the read and atomic replacement, never during input.
    check_path(path)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        data = read_settings(path)
        languages = data["languages"]
        if previous is not None and previous != languages:
            raise ValueError("Language preferences changed during setup. Run setup again.")
        languages.update(changes)
        descriptor, name = tempfile.mkstemp(dir=path.parent)
        temp = Path(name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as target:
                json.dump(data, target, ensure_ascii=False, indent=2)
                target.write("\n")
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        return languages
    finally:
        os.close(directory)


def choose_languages(path):
    saved = read_settings(path)["languages"]
    languages = saved.copy()
    for key, (english_prompt, russian_prompt) in QUESTIONS.items():
        if key in languages:
            continue
        russian = languages.get("communication", "").split("-")[0] == "ru"
        if russian:
            prompt = russian_prompt + " [английский, en] "
        else:
            prompt = english_prompt + " [English, en] "
        while True:
            try:
                languages[key] = language_code(input(prompt).strip() or "en")
                break
            except ValueError as exc:
                print("Укажите код языка, например en, ru, fr или pt-BR." if russian else exc)
    russian = languages["communication"].split("-")[0] == "ru"
    if languages != saved:
        update_languages(path, languages, previous=saved)
        labels = ("Общение", "Память", "Журналы") if russian else ("Communication", "Memory", "Journals")
        print(" · ".join(f"{label} — {languages[key]}" for label, key in zip(labels, QUESTIONS)))
    return russian


def defaults(root):
    team = {}
    for role in ROLES:
        profile = root / "avatars" / role / "IDENTITY.md"
        heading, description, *_ = profile.read_text(encoding="utf-8").split("\n\n")
        team[role] = {"name": heading.removeprefix("# ").strip(), "description": description.strip()}
    return team


def validate(team, original, *, saved=False):
    if not isinstance(team, dict) or team.keys() != original.keys():
        raise ValueError("Include all seven roles in the team directory.")
    names = {role: role for role in ROLES}
    # New translations can introduce a title that was a valid name at approval.
    if not saved:
        names.update({p["name"].casefold(): role for role, p in original.items()})
    for role, profile in team.items():
        if not isinstance(profile, dict) or profile.keys() != {"name", "description"}:
            raise ValueError(f"{role} requires name and description.")
        for field, value in profile.items():
            if not isinstance(value, str) or not value.strip() or not value.isprintable():
                raise ValueError(f"{role} requires one nonempty line for {field}.")
            profile[field] = value.strip()
        name = profile["name"].casefold()
        if name in names and names[name] != role:
            raise ValueError(f'Name “{profile["name"]}” already belongs to {names[name]}.')
        names[name] = role


def interview(team, original, russian):
    print("Придумай имена аватарам и проверь описания. Enter оставляет текущий вариант." if russian else
          "Name the avatars and review their descriptions. Press Enter to keep a value.")
    label = "Имя" if russian else "Name"
    description = "Новое описание или Enter — " if russian else "New description or Enter — "
    while True:
        for role, profile in team.items():
            print(f'\n{original[role]["name"]} ({role}) — {profile["description"]}')
            profile["name"] = input(f'{label} [{profile["name"]}] — ').strip() or profile["name"]
            profile["description"] = input(description).strip() or profile["description"]
        try:
            validate(team, original)
        except ValueError as exc:
            print(exc, "Исправь данные. Остальные ответы сохранены до конца диалога." if russian else
                  "Please correct the entry. Your other answers are kept for this interview.")
            continue
        print("\nПроверь состав команды" if russian else "\nReview the team")
        for role, profile in team.items():
            print(f'{role} · {profile["name"]} — {profile["description"]}')
        prompt = ("Согласовать имена и описания? [да / изменить / отложить] " if russian else
                  "Approve names and descriptions? [yes / edit / later] ")
        answer = input(prompt).strip().casefold()
        if answer not in ("edit", "изменить"):
            return answer in ("да", "yes", "y", "д")


def main():
    parser = argparse.ArgumentParser(description="Set up your local Crew team.", allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="print profiles without an interview")
    mode.add_argument("--approve", action="store_true", help="save approved profiles from JSON on stdin")
    mode.add_argument("--languages", action="store_true", help="show or update language choices as JSON")
    for key in QUESTIONS:
        parser.add_argument(f"--{key}", metavar="CODE", help=f"set {key} language with --languages")
    args = parser.parse_args()
    settings = ROOT / ".local/settings.json"
    changes = {key: language_code(vars(args)[key]) for key in QUESTIONS if vars(args)[key] is not None}
    if args.languages:
        languages = update_languages(settings, changes) if changes else read_settings(settings)["languages"]
        print(json.dumps({"languages": {k: languages[k] for k in QUESTIONS if k in languages}}))
        return
    if changes:
        parser.error("Use --languages to update language preferences.")
    path = ROOT / ".local/avatars.json"
    check_path(path)
    russian = not (args.approve or args.preview) and choose_languages(settings)
    count = initialize(ROOT)
    print(f"Новых локальных файлов — {count}" if russian else f"New local files — {count}", file=sys.stderr)
    original = defaults(ROOT)
    if path.exists():
        if args.approve:
            parser.error("Profiles already approved. Existing file preserved.")
        team = json.loads(path.read_text(encoding="utf-8"))
        validate(team, original, saved=True)
        print("Профили уже согласованы." if russian else "Profiles already approved.", file=sys.stderr)
    elif args.preview:
        team = original
        print("Choose names and approve the avatar descriptions.", file=sys.stderr)
    else:
        if args.approve:
            team = json.load(sys.stdin)
            validate(team, original)
        else:
            team = {role: profile.copy() for role, profile in original.items()}
            if not interview(team, original, russian):
                print("Знакомство отложено. Действуют названия ролей." if russian else
                      "Approval deferred. Crew will use role titles.")
                return
        with path.open("x", encoding="utf-8") as target:
            target.write(json.dumps(team, ensure_ascii=False, indent=2) + "\n")
        print("Имена и описания сохранены в .local/avatars.json." if russian else
              "Names and descriptions saved to .local/avatars.json.")
    if args.preview:
        print(json.dumps(team, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print("\nSetup paused. Run it again to continue.")
    except (OSError, ValueError) as exc:
        sys.exit(f"Crew setup failed — {exc}")
