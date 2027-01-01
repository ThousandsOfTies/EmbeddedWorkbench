package main

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestProductInfoAndConfig(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "EvvDemo-M5")
	if err := run([]string{
		"product", "create", dir,
		"--board-profile", "arduino-esp32",
		"--onboard",
		"--simulator", "renode",
		"--simulator-profile", "esp32s3",
		"--target-profile", "esp32s3",
		"--sim-profile", "esp32s3",
		"--runtime", "wslc",
	}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "hardware", "connections.csv")); !os.IsNotExist(err) {
		t.Fatal("--onboard should not create hardware/connections.csv")
	}

	var out bytes.Buffer
	if err := run([]string{"product", "--root", dir, "info"}, &out); err != nil {
		t.Fatal(err)
	}
	text := out.String()
	for _, want := range []string{"id: demo-m5", "board_profile: arduino-esp32", "renode(esp32s3)", "build_runtime: wslc", "onboard=true"} {
		if !strings.Contains(text, want) {
			t.Errorf("info output missing %q:\n%s", want, text)
		}
	}

	out.Reset()
	if err := run([]string{"product", "--root", dir, "info", "--json"}, &out); err != nil {
		t.Fatal(err)
	}
	var info productInfoOutput
	if err := json.Unmarshal(out.Bytes(), &info); err != nil {
		t.Fatal(err)
	}
	if info.ID != "demo-m5" || info.Simulators.Declared["renode"] != "esp32s3" {
		t.Fatalf("unexpected info json: %+v", info)
	}

	// Preserve unrelated keys across config set / unset.
	if err := run([]string{"product", "--root", dir, "config", "set", "custom.note", "hello"}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	if err := run([]string{"product", "--root", dir, "config", "set", "evv.build_profiles.merge_bin", "true", "--json"}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	out.Reset()
	if err := run([]string{"product", "--root", dir, "config", "show", "--key", "custom.note"}, &out); err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(out.String()) != "hello" {
		t.Fatalf("got custom.note=%q", out.String())
	}
	out.Reset()
	if err := run([]string{"product", "--root", dir, "config", "show", "--key", "evv.build_profiles.merge_bin"}, &out); err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(out.String()) != "true" {
		t.Fatalf("got merge_bin=%q", out.String())
	}

	if err := run([]string{"product", "--root", dir, "config", "unset", "custom.note"}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	if err := run([]string{"product", "--root", dir, "config", "show", "--key", "custom.note"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected missing key after unset")
	}
	// Protected keys must not be unset.
	for _, key := range []string{"schema_version", "id", "components", "components.application", "components.board"} {
		if err := run([]string{"product", "--root", dir, "config", "unset", key}, &bytes.Buffer{}); err == nil {
			t.Errorf("expected protected key error for %s", key)
		}
	}
	// Wiring commands reject onboard products cleanly.
	if err := run([]string{"product", "--root", dir, "wiring", "list"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected error for wiring list on onboard product")
	}
}

func TestProductWiringCRUDAndValidation(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "EvvWireTest")
	if err := run([]string{"product", "create", dir}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}

	if err := run([]string{"product", "--root", dir, "wiring", "add", "button:1.l", "board:11", "button"}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	if err := run([]string{"product", "--root", dir, "wiring", "add", "board:12", "led:A", "led"}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	// Undirected duplicate and self-connection must fail.
	if err := run([]string{"product", "--root", dir, "wiring", "add", "board:11", "button:1.l", "button"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected duplicate wire rejection")
	}
	if err := run([]string{"product", "--root", dir, "wiring", "add", "board:11", "board:11", "loop"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected self-connection rejection")
	}

	var out bytes.Buffer
	if err := run([]string{"product", "--root", dir, "wiring", "validate"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "OK: 2 wires") {
		t.Fatalf("unexpected validate output: %s", out.String())
	}

	out.Reset()
	if err := run([]string{"product", "--root", dir, "wiring", "list", "--json"}, &out); err != nil {
		t.Fatal(err)
	}
	var wires []wireEntry
	if err := json.Unmarshal(out.Bytes(), &wires); err != nil {
		t.Fatal(err)
	}
	if len(wires) != 2 || wires[0].Signal != "button" || wires[1].Signal != "led" {
		t.Fatalf("unexpected wires: %+v", wires)
	}

	// Remove by reversed endpoint order.
	if err := run([]string{"product", "--root", dir, "wiring", "remove", "led:A", "board:12"}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	if err := run([]string{"product", "--root", dir, "wiring", "remove", "led:A", "board:12"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected error removing absent wire")
	}
	out.Reset()
	if err := run([]string{"product", "--root", dir, "wiring", "validate"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "OK: 1 wires") {
		t.Fatalf("unexpected validate output after remove: %s", out.String())
	}
}

func TestCreateRejectsHalfSimulatorFlags(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "EvvBadSim")
	if err := run([]string{"product", "create", dir, "--simulator", "renode"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected error when --simulator-profile is missing")
	}
}
