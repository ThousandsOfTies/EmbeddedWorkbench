package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestServicesResolveAndEnv(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "services.json")
	data := `{"display":"ws://127.0.0.1:8080/ws","sticks3.display-spi":"tcp://127.0.0.1:5300","panel.health":"http://127.0.0.1:8080/health"}`
	if err := os.WriteFile(file, []byte("\ufeff"+data), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("EVV_SERVICES", "")

	var out bytes.Buffer
	if err := run([]string{"services", "resolve", "display"}, &out); err == nil {
		t.Fatal("expected error without file or EVV_SERVICES")
	}

	out.Reset()
	if err := run([]string{"services", "--file", file, "resolve", "display", "--scheme", "ws"}, &out); err != nil {
		t.Fatal(err)
	}
	if got := strings.TrimSpace(out.String()); got != "ws://127.0.0.1:8080/ws" {
		t.Fatalf("got %q", got)
	}

	if err := run([]string{"services", "--file", file, "resolve", "display", "--scheme", "tcp"}, &out); err == nil {
		t.Fatal("expected scheme mismatch error")
	}

	t.Setenv("EVV_SERVICES", file)
	out.Reset()
	if err := run([]string{"services", "resolve", "sticks3.display-spi", "--scheme", "tcp"}, &out); err != nil {
		t.Fatal(err)
	}
	if got := strings.TrimSpace(out.String()); got != "tcp://127.0.0.1:5300" {
		t.Fatalf("got %q", got)
	}
}

func TestServicesRejectInvalidDictionaries(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "services.json")
	badCases := []string{
		`{}`,
		`[]`,
		`null`,
		`{"x":"ws://a","x":"ws://b"}`,
		`{`,
		`{"bad name":"ws://a"}`,
		`{"x":42}`,
		`{"x":"tcp://a"}`,
		`{"x":"tcp://a:0"}`,
		`{"x":"tcp://a:70000"}`,
		`{"x":"tcp://a:1/path"}`,
		`{"x":"ws://user@a"}`,
		`{"x":"file:///tmp/socket"}`,
		`{"x":"ws://a:80/ws?q=1"}`,
	}
	for _, raw := range badCases {
		if err := os.WriteFile(file, []byte(raw), 0600); err != nil {
			t.Fatal(err)
		}
		if err := run([]string{"services", "--file", file, "resolve", "x"}, &bytes.Buffer{}); err == nil {
			t.Errorf("expected error for %s", raw)
		}
	}
}

func TestServicesExportHeaderAndWeb(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "services.json")
	data := `{"display":"ws://127.0.0.1:8080/ws","sticks3.display-spi":"tcp://127.0.0.1:5300","a.b":"ws://a","a-b":"ws://b"}`
	if err := os.WriteFile(file, []byte(data), 0600); err != nil {
		t.Fatal(err)
	}

	headerOut := filepath.Join(dir, "services.h")
	if err := run([]string{"services", "--file", file, "export", "--format", "header", "--output", headerOut, "sticks3.display-spi"}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	header, err := os.ReadFile(headerOut)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(header), `#define EVV_SERVICE_STICKS3_DISPLAY_SPI "tcp://127.0.0.1:5300"`) {
		t.Fatalf("unexpected header: %s", header)
	}
	if strings.Contains(string(header), "ws://") {
		t.Fatalf("header leaked unselected service: %s", header)
	}

	// Ambiguous header names must fail.
	if err := run([]string{"services", "--file", file, "export", "--format", "header", "--output", headerOut, "a.b", "a-b"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected ambiguous header error")
	}

	// Web export allows only ws/wss and never overwrites source dictionary.
	webOut := filepath.Join(dir, "services.mjs")
	if err := run([]string{"services", "--file", file, "export", "--format", "web", "--output", webOut, "display", "sticks3.display-spi"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected tcp rejection for web export")
	}
	if _, err := os.Stat(webOut); !os.IsNotExist(err) {
		t.Fatal("failed web export should not create output file")
	}
	if err := run([]string{"services", "--file", file, "export", "--format", "web", "--output", webOut, "display"}, &bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	web, err := os.ReadFile(webOut)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(web), `"ws://127.0.0.1:8080/ws"`) || strings.Contains(string(web), "tcp://") {
		t.Fatalf("unexpected web module: %s", web)
	}
	if err := run([]string{"services", "--file", file, "export", "--format", "header", "--output", file, "display"}, &bytes.Buffer{}); err == nil {
		t.Fatal("expected overwrite protection error")
	}
}
