"""Generate both ESP32 pin constants and the Wokwi circuit before compilation."""

import json
from pathlib import Path
import sys

Import("env")

project = Path(env.subst("$PROJECT_DIR"))
generated = Path(env.subst("$BUILD_DIR")) / "generated"
sys.path.insert(0, str(project.parents[1]))
from embedded_workbench.wiring import connected_endpoint, read_connections

diagram = json.loads((project / "diagram.template.json").read_text(encoding="utf-8"))
wires = read_connections(project / "hardware/connections.csv",
                         {part["id"] for part in diagram["parts"]} | {"$serialMonitor"})


def gpio_for(terminal, signal):
    endpoint = connected_endpoint(wires, terminal, signal)
    if endpoint is None or endpoint[0] != "esp":
        return -1
    gpio = endpoint[1]
    if not gpio.isdecimal():
        return -1
    return int(gpio)


button = gpio_for(("button", "1.l"), "button")
led = gpio_for(("r1", "2"), "led")

def wokwi_endpoint(endpoint):
    device, pin = endpoint
    if device == "esp" and pin.isdecimal():
        pin = f"D{int(pin)}"
    return f"{device}:{pin}"

colors = {"button": "blue", "led": "green", "ground": "black", "serial": ""}
diagram["connections"] = [
    [wokwi_endpoint(wire.source), wokwi_endpoint(wire.target), colors.get(wire.signal, ""), []]
    for wire in wires
]

def write_generated(path, content):
    if not path.is_file() or path.read_text(encoding="utf-8") != content:
        path.write_text(content, encoding="utf-8", newline="\n")

generated.mkdir(parents=True, exist_ok=True)
write_generated(generated / "pins.h",
                f"#pragma once\nnamespace pins {{\n"
                f"constexpr int button = {button};\nconstexpr int led = {led};\n}}\n")
write_generated(project / "diagram.json", json.dumps(diagram, indent=2) + "\n")
scenario = (project / "button.test.yaml.in").read_text(encoding="utf-8")
if led >= 0:
    scenario = scenario.replace("@LED_GPIO@", str(led))
else:
    scenario = "".join(line for line in scenario.splitlines(keepends=True) if "@LED_GPIO@" not in line)
write_generated(project / "button.test.yaml", scenario)
env.Append(CPPPATH=[str(generated)])
