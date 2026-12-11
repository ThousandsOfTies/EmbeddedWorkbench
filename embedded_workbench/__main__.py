"""Entry point for evv."""

import argparse
from pathlib import Path
import subprocess
import sys

from .product import hook_command, product_command, read_product


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="evv",
        description="Embedded Workbench for embedded application development and testing.",
    )
    commands = parser.add_subparsers(dest="action", required=True)
    test = commands.add_parser("test", help="Run a local test command")
    test.add_argument("command", nargs=argparse.REMAINDER, help="Command and its arguments")
    product = commands.add_parser("product", help="Validate, build or simulate a Product")
    product.add_argument("--root", type=Path, default=Path.cwd(), help="Product directory")
    actions = product.add_subparsers(dest="product_action", required=True)
    actions.add_parser("validate", help="Check the Product and its pinned components")
    build = actions.add_parser("build", help="Run the Product build")
    build.add_argument("--for", dest="environment", choices=("target", "simulation"), default="target")
    simulation = actions.add_parser("sim", help="Run or manage the Product's local simulator")
    simulation.add_argument("operation", choices=("run", "start", "status", "stop", "test"))
    simulation.add_argument("arguments", nargs=argparse.REMAINDER, help="Arguments after --")
    args = parser.parse_args(argv)

    if args.action == "product":
        root = args.root.resolve()
        try:
            if args.product_action == "sim":
                return run_simulation(root, args.operation, args.arguments)
            command = product_command(root, args.product_action, getattr(args, "environment", "target"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as error:
            print(f"evv product: {error}", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            return 130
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


def run_simulation(root, operation, arguments):
    from . import simulation

    settings = read_product(root).get("evv", {}).get("simulator")
    if not settings:
        raise ValueError("No local simulator declared for this Product")
    if arguments[:1] == ["--"]:
        arguments = arguments[1:]
    if operation in settings:
        command = hook_command(root, settings[operation])
        return run_command([*command, *arguments], cwd=root, label="evv product sim")
    if operation == "test":
        raise ValueError("No simulator test declared for this Product")
    if operation in {"status", "stop"} and arguments:
        raise ValueError(f"sim {operation} takes no arguments")
    command = hook_command(root, settings["run"]) if operation == "start" else []
    return simulation.manage(root, operation, [*command, *arguments], settings.get("health_url"))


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
