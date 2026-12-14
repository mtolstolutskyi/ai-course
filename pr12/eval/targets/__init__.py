import importlib
TARGETS = {'drafts': 'targets.drafts', 'agent': 'targets.agent'}

def load(name: str):
    if name not in TARGETS:
        raise SystemExit(f"невідома функція: {name}; є такі: {', '.join(TARGETS)}")
    return importlib.import_module(TARGETS[name])
