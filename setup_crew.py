"""Create local state on first use, preserving all existing files."""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
ROLES = "cto analyst architect developer qa security devops".split()
SECTIONS = {
    "projects": "Проекты", "feedback": "Решения владельца",
    "lessons": "Уроки", "bitter_lessons": "Горькие уроки",
    "reference": "Справочные материалы", "archive": "Архив",
}


def scaffold():
    yield "NOW.md", "# Текущее состояние\n\n## В работе\n"
    yield "LOG.md", "# Журнал\n"
    yield "TASKS.md", "# Реестр задач\n\n| ID | Проект | Задача | Материалы |\n|---|---|---|---|\n"
    yield ".local/needs.md", "# Потребности в навыках\n"
    for role in ROLES:
        yield f"avatars/{role}/journal/TASKS.md", (
            "# Журнал участника\n\n| ID | Дата | Результат | Проверка |\n|---|---|---|---|\n")
        index = "# Карта памяти\n\n"
        for key, title in SECTIONS.items():
            yield f"avatars/{role}/memory/{key}/README.md", f"# {title}\n"
            index += f"- [{title}]({key}/README.md)\n"
        yield f"avatars/{role}/memory/MEMORY.md", index


def check_path(path):
    if path.resolve() != path or path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"Недопустимый путь или ссылка — {path}")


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


def defaults(root):
    team = {}
    for role in ROLES:
        profile = root / "avatars" / role / "IDENTITY.md"
        heading, description, *_ = profile.read_text(encoding="utf-8").split("\n\n")
        team[role] = {"name": heading.removeprefix("# ").strip(), "description": description.strip()}
    return team


def validate(team, original):
    if not isinstance(team, dict) or team.keys() != original.keys():
        raise ValueError("Нужны все семь ролей из карты команды.")
    names = {role: role for role in ROLES}
    names.update({p["name"].casefold(): role for role, p in original.items()})
    for role, profile in team.items():
        if not isinstance(profile, dict) or profile.keys() != {"name", "description"}:
            raise ValueError(f"{role} — нужны поля name и description.")
        for field, value in profile.items():
            if not isinstance(value, str) or not value.strip() or not value.isprintable():
                raise ValueError(f"{role} — укажи {field} одной непустой строкой.")
            profile[field] = value.strip()
        name = profile["name"].casefold()
        if name in names and names[name] != role:
            raise ValueError(f'Имя «{profile["name"]}» уже относится к роли {names[name]}.')
        names[name] = role


def interview(team, original):
    print("Придумай имена аватарам и проверь описания. Enter оставляет текущий вариант.")
    while True:
        for role, profile in team.items():
            print(f'\n{original[role]["name"]} ({role}) — {profile["description"]}')
            profile["name"] = input(f'Имя [{profile["name"]}] — ').strip() or profile["name"]
            profile["description"] = input("Новое описание или Enter — ").strip() or profile["description"]
        try:
            validate(team, original)
        except ValueError as exc:
            print(f"{exc} Исправь данные. Остальные ответы сохранены до конца диалога.")
            continue
        print("\nПроверь состав команды")
        for role, profile in team.items():
            print(f'{role} · {profile["name"]} — {profile["description"]}')
        answer = input("Согласовать имена и описания? [да / изменить / отложить] ").strip().casefold()
        if answer != "изменить":
            return answer in ("да", "yes", "y", "д")


def main():
    parser = argparse.ArgumentParser(description="Подготовить локальную команду Crew.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="показать профили без диалога")
    mode.add_argument("--approve", action="store_true", help="принять согласованный JSON из stdin")
    args = parser.parse_args()
    path = ROOT / ".local/avatars.json"
    check_path(path)
    print(f"Новых локальных файлов — {initialize(ROOT)}", file=sys.stderr)
    original = defaults(ROOT)
    if path.exists():
        if args.approve:
            parser.error("Профили уже согласованы. Существующий файл сохранён.")
        team = json.loads(path.read_text(encoding="utf-8"))
        validate(team, original)
        print("Профили уже согласованы.", file=sys.stderr)
    elif args.preview:
        team = original
        print("Придумай имена и согласуй описания аватаров.", file=sys.stderr)
    else:
        if args.approve:
            team = json.load(sys.stdin)
            validate(team, original)
        else:
            team = {role: profile.copy() for role, profile in original.items()}
            if not interview(team, original):
                print("Знакомство отложено. Действуют названия ролей.")
                return
        with path.open("x", encoding="utf-8") as target:
            target.write(json.dumps(team, ensure_ascii=False, indent=2) + "\n")
        print("Имена и описания сохранены в .local/avatars.json.")
    if args.preview:
        print(json.dumps(team, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print("\nЗнакомство отложено. Повтори запуск для согласования.")
    except (OSError, ValueError) as exc:
        sys.exit(f"Ошибка настройки Crew — {exc}")
