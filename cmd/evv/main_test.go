package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCLIHelpAndErrors(t *testing.T) {
	for _, tc := range []struct {
		args string
		want string
		fail bool
	}{
		{"--version", "evv ", false},
		{"--help", "Usage:", false},
		{"product --help", "validate", false},
		{"sim --help", "list", false},
		{"services --help", "resolve", false},
		{"sim --root", "requires", true},
		{"test", "provide a test command", true},
		{"sim list extra", "usage", true},
		{"product unknown", "unknown", true},
		{"unknown", "unknown command", true},
	} {
		var out bytes.Buffer
		err := run(strings.Fields(tc.args), &out)
		if err != nil {
			out.WriteString(err.Error())
		}
		if (err != nil) != tc.fail || !strings.Contains(out.String(), tc.want) {
			t.Errorf("%s: result %q, err %v", tc.args, out.String(), err)
		}
	}
}

func TestSimList(t *testing.T) {
	dir := t.TempDir()
	for _, tc := range []struct {
		data, want string
		fail       bool
	}{
		{`{"schema_version":1,"evv":{"simulator":{"run":["never.py"]},"simulators":{"openvmm":{"profile":"blink"}}}}`, "local (default)  Product simulator\nopenvmm (experimental, Windows ARM64)  blink\n", false},
		{`{"schema_version":1,"evv":{"simulator":{"run":["never.py"]},"simulators":{"renode":{"profile":"esp32s3"}}}}`, "local (default)  Product simulator\nrenode  esp32s3\n", false},
		{`{"schema_version":1,"evv":{"simulators":{"renode":{}}}}`, "", true},
		{`{"schema_version":1,"evv":{"simulators":{"openvmm":{}}}}`, "", true},
		{`{"schema_version":1}`, "", false},
		{`{"schema_version":2}`, "", true},
		{`{`, "", true},
	} {
		if err := os.WriteFile(filepath.Join(dir, "product.json"), []byte("\ufeff"+tc.data), 0600); err != nil {
			t.Fatal(err)
		}
		var out bytes.Buffer
		err := run([]string{"sim", "--root", dir, "list"}, &out)
		if (err != nil) != tc.fail || out.String() != tc.want {
			t.Errorf("%s: got %q, err %v", tc.data, out.String(), err)
		}
	}
}
