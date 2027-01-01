package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

type productManifest struct {
	SchemaVersion int               `json:"schema_version"`
	ID            string            `json:"id"`
	Components    map[string]string `json:"components"`
	BoardProfile  string            `json:"board_profile"`
	Hardware      struct {
		Connections string `json:"connections"`
	} `json:"hardware"`
	Evv *productEvv `json:"evv"`
}

type productEvv struct {
	Validator       json.RawMessage            `json:"validator"`
	TargetBuild     json.RawMessage            `json:"target_build"`
	SimulationBuild json.RawMessage            `json:"simulation_build"`
	Device          map[string]json.RawMessage `json:"device"`
	Simulator       map[string]json.RawMessage `json:"simulator"`
	Simulators      map[string]struct {
		Profile string `json:"profile"`
	} `json:"simulators"`
}

func productPath(root, rel string) (string, error) {
	if rel == "" || filepath.IsAbs(rel) || strings.HasPrefix(rel, "/") || strings.HasPrefix(rel, `\`) {
		return "", fmt.Errorf("expected a path inside the Product: %s", rel)
	}
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return "", err
	}
	if resolvedRoot, err := filepath.EvalSymlinks(absRoot); err == nil {
		absRoot = resolvedRoot
	}
	joined := filepath.Join(absRoot, filepath.FromSlash(rel))
	if resolved, err := filepath.EvalSymlinks(joined); err == nil {
		joined = resolved
	} else {
		joined = filepath.Clean(joined)
	}
	relCheck, err := filepath.Rel(absRoot, joined)
	if err != nil || relCheck == "." || relCheck == ".." || strings.HasPrefix(relCheck, ".."+string(filepath.Separator)) {
		return "", fmt.Errorf("expected a path inside the Product: %s", rel)
	}
	return joined, nil
}

func readProduct(root string) (*productManifest, error) {
	if root == "" {
		root = "."
	}
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return nil, err
	}
	data, err := os.ReadFile(filepath.Join(absRoot, "product.json"))
	if err != nil {
		return nil, err
	}
	var m productManifest
	if err := json.Unmarshal(bytes.TrimPrefix(data, []byte{0xef, 0xbb, 0xbf}), &m); err != nil {
		return nil, fmt.Errorf("product.json: %w", err)
	}
	if m.SchemaVersion != 1 {
		return nil, fmt.Errorf("unsupported product.json schema_version %d", m.SchemaVersion)
	}
	if m.Components["application"] == "" || m.Components["board"] == "" {
		return nil, fmt.Errorf("the Product must select an application and a board")
	}
	seenPaths := make(map[string]string, len(m.Components))
	for role, rel := range m.Components {
		p, err := productPath(absRoot, rel)
		if err != nil {
			return nil, err
		}
		entries, err := os.ReadDir(p)
		if err != nil || len(entries) == 0 {
			return nil, fmt.Errorf("missing %s component: %s. Initialize the Git submodules.", role, rel)
		}
		key := p
		if runtime.GOOS == "windows" {
			key = strings.ToLower(p)
		}
		if prev, dup := seenPaths[key]; dup {
			return nil, fmt.Errorf("Product components %s and %s select the same directory", prev, role)
		}
		seenPaths[key] = role
	}
	return &m, nil
}

func scriptCommand(root, entry string) ([]string, error) {
	script, err := productPath(root, entry)
	if err != nil {
		return nil, err
	}
	info, err := os.Stat(script)
	if err != nil || info.IsDir() {
		return nil, fmt.Errorf("missing Product entry point: %s", entry)
	}
	switch strings.ToLower(filepath.Ext(script)) {
	case ".py":
		py, err := findPython()
		if err != nil {
			return nil, err
		}
		return []string{py, script}, nil
	case ".sh":
		if runtime.GOOS == "windows" {
			return nil, fmt.Errorf("run this Product's shell entry point in Linux or WSL")
		}
		return []string{"bash", script}, nil
	case ".js", ".cjs", ".mjs":
		return []string{"node", script}, nil
	default:
		return nil, fmt.Errorf("unsupported Product entry point: %s", entry)
	}
}

func hookCommand(root string, raw json.RawMessage) ([]string, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return nil, fmt.Errorf("a Product hook must be a script or a list with a script and its arguments")
	}
	if trimmed[0] == '"' {
		var entry string
		if err := json.Unmarshal(trimmed, &entry); err != nil || entry == "" {
			return nil, fmt.Errorf("a Product hook must be a script or a list with a script and its arguments")
		}
		return scriptCommand(root, entry)
	}
	if trimmed[0] == '[' {
		var items []string
		if err := json.Unmarshal(trimmed, &items); err != nil || len(items) == 0 {
			return nil, fmt.Errorf("a Product hook must be a script or a list with a script and its arguments")
		}
		base, err := scriptCommand(root, items[0])
		if err != nil {
			return nil, err
		}
		return append(base, items[1:]...), nil
	}
	return nil, fmt.Errorf("a Product hook must be a script or a list with a script and its arguments")
}

func hasRaw(raw json.RawMessage) bool {
	t := bytes.TrimSpace(raw)
	return len(t) > 0 && !bytes.Equal(t, []byte("null"))
}

func productCommand(root, action, environment string) ([]string, error) {
	m, err := readProduct(root)
	if err != nil {
		return nil, err
	}
	if action == "validate" {
		if m.Evv != nil && hasRaw(m.Evv.Validator) {
			cmd, err := hookCommand(root, m.Evv.Validator)
			if err != nil {
				return nil, err
			}
			return append(cmd, "validate"), nil
		}
		if toolsRel, ok := m.Components["tools"]; ok && toolsRel != "" {
			entry, err := productPath(root, filepath.Join(toolsRel, "composition", "cli.py"))
			if err != nil {
				return nil, err
			}
			info, err := os.Stat(entry)
			if err != nil || info.IsDir() {
				return nil, fmt.Errorf("no composition validator in %s", toolsRel)
			}
			py, err := findPython()
			if err != nil {
				return nil, err
			}
			absRoot, err := filepath.Abs(root)
			if err != nil {
				return nil, err
			}
			return []string{py, entry, "--root", absRoot, "validate"}, nil
		}
		if m.Hardware.Connections == "" {
			return nil, fmt.Errorf("missing Product wiring: hardware.connections")
		}
		wiring, err := productPath(root, m.Hardware.Connections)
		if err != nil {
			return nil, err
		}
		if info, err := os.Stat(wiring); err != nil || info.IsDir() {
			return nil, fmt.Errorf("missing Product wiring: %s", m.Hardware.Connections)
		}
		return nil, nil
	}

	var rawHook json.RawMessage
	if m.Evv == nil {
		if _, hasTools := m.Components["tools"]; !hasTools && environment == "target" {
			rawHook = json.RawMessage(`"build.py"`)
		}
	} else {
		if environment == "simulation" {
			rawHook = m.Evv.SimulationBuild
		} else {
			rawHook = m.Evv.TargetBuild
		}
	}
	if !hasRaw(rawHook) {
		return nil, fmt.Errorf("no %s build declared for this Product", environment)
	}
	return hookCommand(root, rawHook)
}

func runProduct(root, action string, args []string, out, errOut io.Writer) error {
	if root == "" {
		root = "."
	}
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return err
	}
	switch action {
	case "info":
		return runProductInfo(absRoot, args, out)

	case "config":
		return runProductConfig(absRoot, args, out)

	case "wiring":
		return runProductWiring(absRoot, args, out)

	case "validate":
		if len(args) != 0 {
			return fmt.Errorf("usage: evv product [--root DIR] validate")
		}
		cmd, err := productCommand(absRoot, "validate", "target")
		if err != nil {
			return err
		}
		if len(cmd) == 0 {
			fmt.Fprintf(out, "Product inputs found: %s\n", absRoot)
			return nil
		}
		return runCommand(cmd, absRoot, withWorkbenchEnv(absRoot, nil), out, errOut)

	case "build":
		environment := "target"
		simulator := ""
		for i := 0; i < len(args); i++ {
			a := args[i]
			switch {
			case a == "--for":
				if i+1 >= len(args) {
					return fmt.Errorf("--for requires target or simulation")
				}
				i++
				environment = args[i]
			case strings.HasPrefix(a, "--for="):
				environment = strings.TrimPrefix(a, "--for=")
			case a == "--simulator":
				if i+1 >= len(args) {
					return fmt.Errorf("--simulator requires a name")
				}
				i++
				simulator = args[i]
			case strings.HasPrefix(a, "--simulator="):
				simulator = strings.TrimPrefix(a, "--simulator=")
			default:
				return fmt.Errorf("unexpected argument %q for product build", a)
			}
		}
		if environment != "target" && environment != "simulation" {
			return fmt.Errorf("invalid --for value %q (expected target or simulation)", environment)
		}
		if environment == "simulation" {
			if simulator == "" {
				simulator = "local"
			}
			return runSim(absRoot, "build", simulator, nil, out, errOut)
		}
		if simulator != "" {
			return fmt.Errorf("--simulator requires --for simulation. Use 'evv sim build'.")
		}
		cmd, err := productCommand(absRoot, "build", "target")
		if err != nil {
			return err
		}
		return runCommand(cmd, absRoot, withWorkbenchEnv(absRoot, nil), out, errOut)

	case "sim":
		return runSimArgs(absRoot, args, out, errOut)

	case "deploy", "start", "status", "stop", "logs", "test":
		if len(args) > 0 && args[0] == "--" {
			args = args[1:]
		}
		m, err := readProduct(absRoot)
		if err != nil {
			return err
		}
		if m.Evv == nil || len(m.Evv.Device) == 0 {
			return fmt.Errorf("no device %s hook declared for this Product (evv.device.%s)", action, action)
		}
		raw, ok := m.Evv.Device[action]
		if !ok || !hasRaw(raw) {
			return fmt.Errorf("no device %s hook declared for this Product (evv.device.%s)", action, action)
		}
		cmd, err := hookCommand(absRoot, raw)
		if err != nil {
			return err
		}
		cmd = append(cmd, args...)
		return runCommand(cmd, absRoot, withWorkbenchEnv(absRoot, nil), out, errOut)

	default:
		return fmt.Errorf("unknown product action %q. See 'evv product --help'", action)
	}
}
