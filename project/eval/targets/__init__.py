import importlib

TARGETS = {"extract": "targets.extract", "api": "targets.api"}


def load(name: str):
    if name not in TARGETS:
        raise SystemExit(f"невідома функція: {name}; є такі: {', '.join(TARGETS)}")
    return importlib.import_module(TARGETS[name])
