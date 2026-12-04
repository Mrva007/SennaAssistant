import json
from pathlib import Path

MODULES_DIR = Path(__file__).resolve().parent.parent / "modules"

def load_modules() -> dict:
    modules = {}
    if not MODULES_DIR.exists():
        return modules

    for folder in sorted(MODULES_DIR.iterdir()):
        if not folder.is_dir() or folder.name.startswith("_"):
            continue
        manifest_path = folder / "manifest.json"
        if manifest_path.exists():
            with open(manifest_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if data.get("enabled", True):
                    data["_path"] = str(folder)
                    modules[data["id"]] = data
    return modules