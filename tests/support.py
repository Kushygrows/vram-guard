"""Load the hyphenated plugin as a package without a Hermes installation."""
from importlib import import_module
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
plugin = import_module(ROOT.name)


def module(name: str):
    return import_module(f"{ROOT.name}.{name}")
