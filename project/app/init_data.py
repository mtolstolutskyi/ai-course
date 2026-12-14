import sys

from . import settings as config
from .storage import Storage


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        settings = config.get()
    except config.ConfigError as exc:
        print(f"Помилка конфігурації: {exc}", file=sys.stderr)
        return 1
    store = Storage(settings.db_path)
    owners = sorted(set(settings.access_tokens.values()))
    added = store.seed_subjects(owners)
    total = sum(len(store.subjects(owner)) for owner in owners)
    store.close()
    print(f"База {settings.db_path}: додано предметів {added}, усього {total} для {len(owners)} користувачів")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
