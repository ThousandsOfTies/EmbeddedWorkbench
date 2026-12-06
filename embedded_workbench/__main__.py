"""Entry point for evv."""

import argparse
from pathlib import Path
import subprocess
import sys

from .product import product_command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="evv",
        description="Embedded Workbench for embedded application development and testing.",
    )
    commands = parser.add_subparsers(dest="action", required=True)
    test = commands.add_parser("test", help="Run a local test command")
    test.add_argument("command", nargs=argparse.REMAINDER, help="Command and its arguments")
    product = commands.add_parser("product", help="Validate or build a Product")
    product.add_argument("--root", type=Path, default=Path.cwd(), help="Product directory")
    actions = product.add_subparsers(dest="product_action", required=True)
    actions.add_parser("validate", help="Check the Product and its pinned components")
    build = actions.add_parser("build", help="Run the Product build")
    build.add_argument("--for", dest="environment", choices=("target", "simulation"), default="target")
    args = parser.parse_args(argv)

    if args.action == "product":
        root = args.root.resolve()
        try:
            command = product_command(root, args.product_action, getattr(args, "environment", "target"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            print(f"evv product: {error}", file=sys.stderr)
            return 2
        if not command:
            print(f"Product inputs found: {root}")
            return 0
        return run_command(command, cwd=root, label="evv product")

    command = args.command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        test.error("provide a test command, for example: evv test -- python -m unittest")

    return run_command(command, label="evv test")


def run_command(command, *, label, cwd=None):
    try:
        result = subprocess.run(command, check=False, cwd=cwd)
    except FileNotFoundError:
        print(f"{label}: command not found: {command[0]}", file=sys.stderr)
        return 127
    except OSError as error:
        print(f"{label}: {error}", file=sys.stderr)
        return 126
    except KeyboardInterrupt:
        return 130

    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
