"""Entry point for evv."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

from .product import hook_command, product_command, product_path, read_product
from .services import Services, registry_path, write_snapshot


def add_sim_commands(simulation):
    simulation.add_argument("--simulator", default="local", help="Simulator name (default: local)")
    operations = simulation.add_subparsers(dest="operation", required=True)
    operations.add_parser("list", help="Show the simulators declared for this Product")
    build = operations.add_parser("build", help="Build simulation inputs using the Product recipe")
    build.add_argument("--simulator", default=argparse.SUPPRESS, help="Choose a simulator from 'sim list'")
    for name, description in (
        ("run", "Run in the foreground"),
        ("start", "Start a background session"),
        ("status", "Check the session"),
        ("stop", "Stop the session"),
        ("logs", "Show recent simulator logs"),
        ("test", "Run the simulator test"),
    ):
        operation = operations.add_parser(name, help=description)
        operation.add_argument("--simulator", default=argparse.SUPPRESS,
                               help="Choose a simulator from 'sim list'")
        operation.add_argument("arguments", nargs=argparse.REMAINDER, help="Arguments after --")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="evv",
        description="Embedded Workbench for embedded application development and testing.",
    )
    commands = parser.add_subparsers(dest="action", required=True)
    product = commands.add_parser("product", help="Validate, build or operate a physical Product")
    product.add_argument("--root", type=Path, default=Path.cwd(), help="Product directory")
    actions = product.add_subparsers(dest="product_action", required=True)
    actions.add_parser("validate", help="Check the Product and its pinned components")
    build = actions.add_parser("build", help="Build the target artifacts")
    build.add_argument("--for", dest="environment", choices=("target", "simulation"), default="target",
                       help="Compatibility option. Use 'evv sim build' for simulation.")
    build.add_argument("--simulator", help="Simulator for --for simulation (default: local)")
    for name in ("deploy", "start", "status", "stop", "logs", "test"):
        operation = actions.add_parser(name, help=f"Run the Product's device {name} hook")
        operation.add_argument("arguments", nargs=argparse.REMAINDER, help="Arguments after --")

    sim = commands.add_parser("sim", help="Build, run or test a Product simulator")
    sim.add_argument("--root", type=Path, default=Path.cwd(), help="Product directory")
    add_sim_commands(sim)
    add_sim_commands(actions.add_parser("sim", help="Compatibility alias for 'evv sim'"))

    test = commands.add_parser("test", help="Run a local test command")
    test.add_argument("command", nargs=argparse.REMAINDER, help="Command and its arguments")
    services = commands.add_parser("services", help="Look up or export named endpoints")
    services.add_argument("--file", type=Path, help="Service dictionary (default: EVV_SERVICES)")
    operations = services.add_subparsers(dest="operation", required=True)
    lookup = operations.add_parser("resolve", help="Print a named endpoint")
    lookup.add_argument("name")
    lookup.add_argument("--scheme", choices=("tcp", "ws", "wss", "http", "https"))
    export = operations.add_parser("export", help="Generate selected names for C/C++ or the WebPanel")
    export.add_argument("--format", choices=("header", "web"), required=True)
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("names", nargs="+")
    args = parser.parse_args(argv)

    if args.action == "services":
        try:
            source = registry_path(args.file)
            directory = Services.load(source)
            if args.operation == "resolve":
                schemes = (args.scheme,) if args.scheme else ()
                print(directory.resolve(args.name, *schemes))
            else:
                if args.output.resolve() == source:
                    raise ValueError("Cannot overwrite the service dictionary")
                write_snapshot(args.output, directory.export(args.names, args.format))
            return 0
        except (OSError, ValueError) as error:
            print(f"evv services: {error}", file=sys.stderr)
            return 2

    if args.action in {"product", "sim"}:
        label = "evv " + args.action
        try:
            root = args.root.resolve()
            if args.action == "sim" or args.product_action == "sim":
                label = "evv sim"
                return run_simulation(root, args.operation, getattr(args, "arguments", []), args.simulator)
            if args.product_action == "build":
                if args.environment == "simulation":
                    return run_simulation(root, "build", [], args.simulator or "local")
                if args.simulator is not None:
                    raise ValueError("--simulator requires --for simulation. Use 'evv sim build'.")
            if args.product_action in {"build", "validate"}:
                command = product_command(root, args.product_action, "target")
            else:
                action = args.product_action
                device = read_product(root).get("evv", {}).get("device", {})
                if action not in device:
                    raise ValueError(f"No device {action} hook declared for this Product (evv.device.{action})")
                command = hook_command(root, device[action])
                command.extend(args.arguments[1:] if args.arguments[:1] == ["--"] else args.arguments)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError) as error:
            print(f"{label}: {error}", file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            return 130
        if not command:
            print(f"Product inputs found: {root}")
            return 0
        return run_command(command, cwd=root, label=label)

    command = args.command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        test.error("provide a test command, for example: evv test -- python -m unittest")

    return run_command(command, label="evv test")


def simulation_services(root, settings):
    """Resolve an opted-in Product's session dictionary before launching any hook."""
    if "services" not in settings and "health_service" not in settings:
        return settings.get("health_url"), None
    if "health_url" in settings:
        raise ValueError("Use health_service with a service dictionary, not health_url")
    if "EVV_SERVICES" in os.environ or "services" not in settings:
        path = registry_path()
    else:
        path = product_path(root, settings["services"])
    directory = Services.load(path)
    url = None
    if "health_service" in settings:
        from .simulation import endpoint

        url = directory.resolve(settings["health_service"], "http")
        endpoint(url)
    return url, {**os.environ, "EVV_SERVICES": str(path)}


def run_simulation(root, operation, arguments, simulator="local"):
    from . import openvmm, simulation

    evv = read_product(root).get("evv", {})
    settings = evv.get("simulator")
    simulators = evv.get("simulators", {})
    profile = simulators.get("openvmm")
    renode = simulators.get("renode")
    if operation == "list":
        if settings:
            print("local (default)  Product simulator")
        if profile is not None:
            print("openvmm (experimental, Windows ARM64) ", openvmm.describe(profile))
        if renode is not None:
            if not isinstance(renode, dict) or not isinstance(renode.get("profile"), str) or not renode["profile"].strip():
                raise ValueError("Invalid Renode simulator profile declaration")
            print(f"renode  {renode['profile']}")
        return 0
    if arguments[:1] == ["--"]:
        arguments = arguments[1:]
    if simulator == "openvmm" and profile is not None:
        return openvmm.manage(root, profile, operation, arguments)
    if simulator == "renode" and renode is not None:
        simulator = "local"
    if simulator != "local":
        raise ValueError(f"Simulator '{simulator}' is not available for this Product. See 'evv sim list'.")
    if operation == "build":
        command = product_command(root, "build", "simulation")
        return run_command(command, cwd=root, label="evv sim build")
    if not settings:
        raise ValueError("No local simulator declared for this Product")
    if operation in {"status", "stop", "logs"} and operation not in settings and arguments:
        raise ValueError(f"sim {operation} takes no arguments")
    # Stopping a session and reading its logs work even if the registry is gone.
    if operation in {"stop", "logs"} and operation not in settings:
        return simulation.manage(root, operation, [], None)
    url, env = simulation_services(root, settings)
    if operation in settings:
        command = hook_command(root, settings[operation])
        return run_command([*command, *arguments], cwd=root, label="evv sim", env=env)
    if operation == "test":
        raise ValueError("No simulator test declared for this Product")
    command = hook_command(root, settings["run"]) if operation == "start" else []
    return simulation.manage(root, operation, [*command, *arguments], url, env=env)


def run_command(command, *, label, cwd=None, env=None):
    try:
        result = subprocess.run(command, check=False, cwd=cwd, env=env)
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
