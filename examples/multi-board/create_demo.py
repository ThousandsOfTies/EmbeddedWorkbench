"""Create a blink app repository with Product branches and their board repos."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "templates"


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True)


def commit(repo, message):
    git(repo, "add", "--all")
    git(repo, "-c", "user.name=Embedded Workbench Demo",
        "-c", "user.email=evv-demo@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", message)


def init(repo, branch="main"):
    git(repo, "init", "-q", "-b", branch)


def create_demo(destination, include_esp32_c3=False):
    destination.mkdir(parents=True, exist_ok=False)
    app = destination / "blink-app"
    shutil.copytree(TEMPLATES / "app", app)
    shutil.copyfile(HERE.parent / "esp32-button-led/src/button_led.h",
                    app / "include/button_led.h")
    init(app, "app")
    commit(app, "Add the portable blink application")

    for profile in sorted((TEMPLATES / "boards").glob("*.json")):
        name = profile.stem
        if name == "esp32-c3-devkitm" and not include_esp32_c3:
            continue
        backend = json.loads(profile.read_text(encoding="utf-8"))["backend"]
        board = destination / f"board-{name}"
        shutil.copytree(TEMPLATES / "board" / backend, board)
        shutil.copyfile(profile, board / "board.json")
        init(board)
        commit(board, f"Add the {name} board adapter")

        branch = f"product/{name}"
        product = destination / f"blink-{name}"
        git(destination, "clone", "-q", "--branch", "app", str(app), str(product))
        git(product, "switch", "--quiet", "--orphan", branch)
        shutil.copytree(TEMPLATES / "product", product, dirs_exist_ok=True)
        (product / "hardware").mkdir()
        shutil.copyfile(TEMPLATES / "wiring" / f"{name}.csv",
                        product / "hardware/connections.csv")
        for repo, source_branch, path in (
            (app, "app", "sources/app"),
            (board, "main", "sources/board"),
        ):
            git(product, "-c", "protocol.file.allow=always", "submodule", "add",
                "-q", "-b", source_branch, f"../{repo.name}", path)
        manifest = {
            "schema_version": 1,
            "id": product.name,
            "components": {"application": "sources/app", "board": "sources/board"},
            "hardware": {"connections": "hardware/connections.csv"},
        }
        (product / "product.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        commit(product, f"Compose the blink application with {name}")
        git(app, "fetch", "--quiet", "--no-tags", str(product), f"HEAD:refs/heads/{branch}")
        print(f"{branch}: {product}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New directory for the demo repositories")
    parser.add_argument("--include-esp32-c3", action="store_true", help="Also create the ESP32-C3 Product")
    args = parser.parse_args()
    try:
        create_demo(args.destination.resolve(), args.include_esp32_c3)
    except (OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Could not create the demo: {error}\n")
