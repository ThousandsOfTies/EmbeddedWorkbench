"""Run Product checks and builds from their pinned composition inputs."""

import json
from pathlib import Path
import sys


def product_path(root: Path, relative: str | Path) -> Path:
    path = Path(relative)
    resolved = (root / path).resolve()
    if path.is_absolute() or root not in resolved.parents:
        raise ValueError(f"Expected a path inside the Product: {relative}")
    return resolved


def script_command(root: Path, entry: str) -> list[str]:
    script = product_path(root, entry)
    if not script.is_file():
        raise ValueError(f"Missing Product entry point: {entry}")
    if script.suffix == ".py":
        return [sys.executable, str(script)]
    if script.suffix == ".sh":
        if sys.platform == "win32":
            raise ValueError("Run this Product's shell entry point in Linux or WSL")
        return ["bash", str(script)]
    if script.suffix in {".js", ".cjs", ".mjs"}:
        return ["node", str(script)]
    raise ValueError(f"Unsupported Product entry point: {entry}")


def read_product(root: Path) -> dict:
    manifest = json.loads((root / "product.json").read_text(encoding="utf-8-sig"))
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported Product manifest version")
    components = manifest["components"]
    if not {"application", "board"} <= components.keys():
        raise ValueError("The Product must select an application and a board")
    paths = {}
    for role, relative in components.items():
        path = product_path(root, relative)
        if not path.is_dir() or not any(path.iterdir()):
            raise ValueError(f"Missing {role} component: {relative}. Initialize the Git submodules.")
        if path in paths:
            raise ValueError(f"Product components {paths[path]} and {role} select the same directory")
        paths[path] = role
    return manifest


def hook_command(root: Path, hook: str | list[str]) -> list[str]:
    if isinstance(hook, str):
        return script_command(root, hook)
    if not isinstance(hook, list) or not hook or not all(isinstance(arg, str) for arg in hook):
        raise ValueError("A Product hook must be a script or a list with a script and its arguments")
    return [*script_command(root, hook[0]), *hook[1:]]


def product_command(root: Path, action: str, environment: str) -> list[str]:
    manifest = read_product(root)
    components = manifest["components"]
    settings = manifest.get("evv")
    if action == "validate":
        validator = (settings or {}).get("validator")
        if validator:
            return [*hook_command(root, validator), "validate"]
        if "tools" in components:
            entry = product_path(root, Path(components["tools"]) / "composition/cli.py")
            if not entry.is_file():
                raise ValueError(f"No composition validator in {components['tools']}")
            return [sys.executable, str(entry), "--root", str(root), "validate"]
        wiring = product_path(root, manifest["hardware"]["connections"])
        if not wiring.is_file():
            raise ValueError(f"Missing Product wiring: {wiring.relative_to(root)}")
        return []

    if settings is None and "tools" not in components and environment == "target":
        entry = "build.py"
    else:
        entry = (settings or {}).get(f"{environment}_build")
    if not entry:
        raise ValueError(f"No {environment} build declared for this Product")
    return hook_command(root, entry)
