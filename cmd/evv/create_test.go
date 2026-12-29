package main

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func testGit(t *testing.T, dir string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v: %s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func TestCreateProduct(t *testing.T) {
	root := filepath.Join(t.TempDir(), "folder with spaces")
	if err := os.Mkdir(root, 0755); err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(root, "EvvBlink-RPI5")
	var output bytes.Buffer
	if err := run([]string{"product", "create", dir}, &output); err != nil {
		t.Fatal(err)
	}
	if branch := testGit(t, dir, "symbolic-ref", "--short", "HEAD"); branch != "main" {
		t.Fatal(branch)
	}
	data, err := os.ReadFile(filepath.Join(dir, "product.json"))
	if err != nil {
		t.Fatal(err)
	}
	var p struct {
		ID         string
		Components map[string]string
		Hardware   struct{ Connections string }
	}
	if err := json.Unmarshal(data, &p); err != nil {
		t.Fatal(err)
	}
	if p.ID != "blink-rpi5" || p.Components["application"] != "repos/app" || p.Components["board"] != "repos/board" || p.Components["tools"] != "repos/tools" || p.Hardware.Connections != "hardware/connections.csv" {
		t.Fatal(string(data))
	}
	csv, err := os.ReadFile(filepath.Join(dir, p.Hardware.Connections))
	if err != nil || string(csv) != "source,source_pin,target,target_pin,signal\n" {
		t.Fatalf("wiring: %q %v", csv, err)
	}
	for _, name := range []string{"src", "repos"} {
		if stat, err := os.Stat(filepath.Join(dir, name)); err != nil || !stat.IsDir() {
			t.Fatal(name)
		}
	}
	if err := run([]string{"sim", "--root", dir, "list"}, io.Discard); err != nil {
		t.Fatal(err)
	}
}

func TestCreateWithComponents(t *testing.T) {
	// Allow only local fixture repositories, even on hosts with network access.
	t.Setenv("GIT_ALLOW_PROTOCOL", "file")
	source := t.TempDir()
	testGit(t, source, "init", "-b", "main")
	testGit(t, source, "-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-m", "fixture")
	head := testGit(t, source, "rev-parse", "HEAD")
	dir := filepath.Join(t.TempDir(), "sample")
	t.Setenv("GIT_INDEX_FILE", filepath.Join(source, "unrelated-index"))
	if err := run([]string{"product", "--root", dir, "create", "--id", "custom", "--app", source, "--board", source, "--tools", source}, io.Discard); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(os.Getenv("GIT_INDEX_FILE")); !os.IsNotExist(err) {
		t.Fatal("creation used an inherited Git index")
	}
	t.Setenv("GIT_INDEX_FILE", filepath.Join(dir, ".git", "index"))
	for _, part := range []string{"repos/app", "repos/board", "repos/tools"} {
		if got := testGit(t, dir, "ls-files", "--stage", part); !strings.HasPrefix(got, "160000 "+head+" ") {
			t.Fatal(got)
		}
	}
	data, err := os.ReadFile(filepath.Join(dir, "product.json"))
	if err != nil || !strings.Contains(string(data), `"id": "custom"`) {
		t.Fatalf("%s %v", data, err)
	}
}

func TestCreateRejectsExistingAndInvalidTargets(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "product.json")
	if err := os.WriteFile(path, []byte("keep"), 0644); err != nil {
		t.Fatal(err)
	}
	target := filepath.Join(dir, "new")
	for _, args := range [][]string{nil, {dir}, {target, "extra"}, {target, "--app"}, {target, "--unknown"}, {target, "--id", "../bad"}} {
		if err := run(append([]string{"product", "create"}, args...), io.Discard); err == nil {
			t.Errorf("unexpected success: %v", args)
		}
	}
	if err := run([]string{"product", "create", target, "--help"}, io.Discard); err != nil {
		t.Fatal(err)
	}
	if data, err := os.ReadFile(path); err != nil || string(data) != "keep" {
		t.Fatalf("%q %v", data, err)
	}
	if entries, err := os.ReadDir(dir); err != nil || len(entries) != 1 {
		t.Fatalf("%v %v", entries, err)
	}
}
