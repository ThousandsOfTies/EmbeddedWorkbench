package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func makeTestProduct(t *testing.T, manifest map[string]any) string {
	t.Helper()
	root := t.TempDir()
	for _, dir := range []string{"repos/app", "repos/board", "repos/tools"} {
		full := filepath.Join(root, dir)
		if err := os.MkdirAll(full, 0755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(full, "README.md"), []byte("ok\n"), 0644); err != nil {
			t.Fatal(err)
		}
	}
	hook := `import json, os, sys
print(json.dumps({"argv": sys.argv[1:], "services": os.environ.get("EVV_SERVICES", "")}))
`
	if err := os.WriteFile(filepath.Join(root, "hook.py"), []byte(hook), 0644); err != nil {
		t.Fatal(err)
	}
	raw, err := json.MarshalIndent(manifest, "", "  ")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "product.json"), raw, 0644); err != nil {
		t.Fatal(err)
	}
	return root
}

func TestProductAndSimHooks(t *testing.T) {
	if _, err := findPython(); err != nil {
		t.Skip("python not available")
	}
	root := makeTestProduct(t, map[string]any{
		"schema_version": 1,
		"id":             "sample",
		"components": map[string]string{
			"application": "repos/app",
			"board":       "repos/board",
			"tools":       "repos/tools",
		},
		"evv": map[string]any{
			"validator":        "hook.py",
			"target_build":     []string{"hook.py", "target-build"},
			"simulation_build": []string{"hook.py", "sim-build"},
			"simulators": map[string]any{
				"renode": map[string]string{"profile": "esp32s3"},
			},
			"simulator": map[string]any{
				"run":  []string{"hook.py", "sim-run"},
				"test": []string{"hook.py", "sim-test"},
			},
			"device": map[string]any{
				"status": []string{"hook.py", "dev-status"},
			},
		},
	})

	var out bytes.Buffer
	if err := run([]string{"product", "--root", root, "validate"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), `"validate"`) {
		t.Fatalf("validate output: %s", out.String())
	}

	out.Reset()
	if err := run([]string{"product", "--root", root, "build"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), `"target-build"`) {
		t.Fatalf("build output: %s", out.String())
	}

	out.Reset()
	if err := run([]string{"product", "--root", root, "build", "--for", "simulation"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), `"sim-build"`) {
		t.Fatalf("sim build output: %s", out.String())
	}

	out.Reset()
	if err := run([]string{"sim", "--root", root, "test", "--simulator", "renode", "--", "--flag"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), `"sim-test"`) || !strings.Contains(out.String(), `"--flag"`) {
		t.Fatalf("renode test output: %s", out.String())
	}

	out.Reset()
	if err := run([]string{"product", "--root", root, "status"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), `"dev-status"`) {
		t.Fatalf("device status output: %s", out.String())
	}

	if err := run([]string{"product", "--root", root, "deploy"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected error for missing evv.device.deploy")
	}
	if err := run([]string{"sim", "--root", root, "start", "--simulator", "openvmm"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected error for undeclared openvmm")
	}
	if err := run([]string{"product", "--root", root, "build", "--simulator", "renode"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected error for --simulator without --for simulation")
	}
}

func TestSimServicesResolutionAndConflict(t *testing.T) {
	if _, err := findPython(); err != nil {
		t.Skip("python not available")
	}
	root := makeTestProduct(t, map[string]any{
		"schema_version": 1,
		"id":             "svc-sample",
		"components": map[string]string{
			"application": "repos/app",
			"board":       "repos/board",
		},
		"evv": map[string]any{
			"simulator": map[string]any{
				"run":            "hook.py",
				"services":       "services.json",
				"health_service": "panel.health",
			},
		},
	})
	svcFile := filepath.Join(root, "services.json")
	if err := os.WriteFile(svcFile, []byte(`{"panel.health":"http://127.0.0.1:8123/health"}`), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("EVV_SERVICES", "")

	var out bytes.Buffer
	if err := run([]string{"sim", "--root", root, "run"}, &out); err != nil {
		t.Fatal(err)
	}
	var got struct {
		Services string `json:"services"`
	}
	if err := json.Unmarshal(bytes.TrimSpace(out.Bytes()), &got); err != nil {
		t.Fatalf("parse %q: %v", out.String(), err)
	}
	if !samePath(got.Services, svcFile) {
		t.Fatalf("got EVV_SERVICES=%q want %q", got.Services, svcFile)
	}

	// Mixing health_url and health_service must fail.
	conflictRoot := makeTestProduct(t, map[string]any{
		"schema_version": 1,
		"id":             "conflict",
		"components":     map[string]string{"application": "repos/app", "board": "repos/board"},
		"evv": map[string]any{
			"simulator": map[string]any{
				"run":            "hook.py",
				"services":       "services.json",
				"health_service": "panel.health",
				"health_url":     "http://127.0.0.1:8888",
			},
		},
	})
	if err := run([]string{"sim", "--root", conflictRoot, "run"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected health_url + health_service conflict error")
	}
}

func TestEvvTestPropagatesExitCode(t *testing.T) {
	py, err := findPython()
	if err != nil {
		t.Skip("python not available")
	}
	var out bytes.Buffer
	if err := run([]string{"test", "--", py, "-c", "print('ok-test')"}, &out); err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(out.String()) != "ok-test" {
		t.Fatalf("unexpected output: %q", out.String())
	}
	err = run([]string{"test", "--", py, "-c", "import sys; sys.exit(7)"}, &bytes.Buffer{})
	var ee exitError
	if !errors.As(err, &ee) || ee.code != 7 {
		t.Fatalf("expected exitError{7}, got %v", err)
	}
}
