package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

type productComponentInfo struct {
	Path        string `json:"path"`
	Initialized bool   `json:"initialized"`
}

type productInfoOutput struct {
	Root          string                          `json:"root"`
	SchemaVersion int                             `json:"schema_version"`
	ID            string                          `json:"id"`
	BoardProfile  string                          `json:"board_profile,omitempty"`
	Components    map[string]productComponentInfo `json:"components"`
	Hardware      map[string]any                  `json:"hardware,omitempty"`
	WireCount     *int                            `json:"wire_count,omitempty"`
	Simulators    struct {
		Local    bool              `json:"local"`
		Declared map[string]string `json:"declared,omitempty"`
	} `json:"simulators"`
	BuildProfiles map[string]any `json:"build_profiles,omitempty"`
	BuildRuntime  string         `json:"build_runtime,omitempty"`
	DeviceHooks   []string       `json:"device_hooks,omitempty"`
}

var protectedConfigKeys = map[string]bool{
	"schema_version":         true,
	"id":                     true,
	"components":             true,
	"components.application": true,
	"components.board":       true,
}

func loadRawProductMap(root string) (string, map[string]any, error) {
	if root == "" {
		root = "."
	}
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return "", nil, err
	}
	manifestPath := filepath.Join(absRoot, "product.json")
	raw, err := os.ReadFile(manifestPath)
	if err != nil {
		return "", nil, err
	}
	raw = bytes.TrimPrefix(raw, []byte{0xef, 0xbb, 0xbf})
	var obj map[string]any
	if err := json.Unmarshal(raw, &obj); err != nil || obj == nil {
		if err != nil {
			return "", nil, fmt.Errorf("product.json: %w", err)
		}
		return "", nil, fmt.Errorf("product.json must be a JSON object")
	}
	if v, ok := obj["schema_version"].(float64); !ok || v != 1 {
		return "", nil, fmt.Errorf("unsupported product.json schema_version")
	}
	return manifestPath, obj, nil
}

func validateProductMap(obj map[string]any) error {
	if v, ok := obj["schema_version"].(float64); !ok || v != 1 {
		return fmt.Errorf("schema_version must remain 1")
	}
	if comps, ok := obj["components"]; ok {
		cm, ok := comps.(map[string]any)
		if !ok {
			return fmt.Errorf("components must be an object")
		}
		for _, req := range []string{"application", "board"} {
			s, ok := cm[req].(string)
			if !ok || strings.TrimSpace(s) == "" {
				return fmt.Errorf("components.%s must be a non-empty string", req)
			}
		}
	}
	return nil
}

func runProductInfo(root string, args []string, out io.Writer) error {
	asJSON := false
	for _, a := range args {
		switch a {
		case "--json":
			asJSON = true
		case "--help", "-h":
			fmt.Fprintln(out, "Usage: evv product [--root DIR] info [--json]")
			return nil
		default:
			return fmt.Errorf("unknown option %q for product info", a)
		}
	}
	if root == "" {
		root = "."
	}
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return err
	}
	_, obj, err := loadRawProductMap(absRoot)
	if err != nil {
		return err
	}

	info := productInfoOutput{
		Root:          absRoot,
		SchemaVersion: 1,
		Components:    make(map[string]productComponentInfo),
	}
	if id, ok := obj["id"].(string); ok {
		info.ID = id
	}
	if bp, ok := obj["board_profile"].(string); ok {
		info.BoardProfile = bp
	}
	if cm, ok := obj["components"].(map[string]any); ok {
		for role, val := range cm {
			rel, _ := val.(string)
			initialized := false
			if rel != "" {
				if p, err := productPath(absRoot, rel); err == nil {
					if entries, err := os.ReadDir(p); err == nil && len(entries) > 0 {
						initialized = true
					}
				}
			}
			info.Components[role] = productComponentInfo{Path: rel, Initialized: initialized}
		}
	}
	if hw, ok := obj["hardware"].(map[string]any); ok {
		copyHW := make(map[string]any)
		for _, k := range []string{"onboard", "connections", "binding", "gpio_device", "spi_device", "i2c_device", "camera_device"} {
			if val, exists := hw[k]; exists {
				copyHW[k] = val
			}
		}
		if len(copyHW) > 0 {
			info.Hardware = copyHW
		}
		if connRel, ok := hw["connections"].(string); ok && connRel != "" {
			if connPath, err := productPath(absRoot, connRel); err == nil {
				if wires, err := readWiringCSV(connPath); err == nil {
					n := len(wires)
					info.WireCount = &n
				}
			}
		}
	}
	if evv, ok := obj["evv"].(map[string]any); ok {
		if sim, ok := evv["simulator"].(map[string]any); ok && len(sim) > 0 {
			info.Simulators.Local = true
		}
		if sims, ok := evv["simulators"].(map[string]any); ok && len(sims) > 0 {
			declared := make(map[string]string, len(sims))
			for name, raw := range sims {
				if spec, ok := raw.(map[string]any); ok {
					if prof, ok := spec["profile"].(string); ok {
						declared[name] = prof
					}
				}
			}
			if len(declared) > 0 {
				info.Simulators.Declared = declared
			}
		}
		if bp, ok := evv["build_profiles"].(map[string]any); ok && len(bp) > 0 {
			info.BuildProfiles = bp
		}
		if rt, ok := evv["build_runtime"].(string); ok {
			info.BuildRuntime = rt
		}
		if dev, ok := evv["device"].(map[string]any); ok && len(dev) > 0 {
			keys := make([]string, 0, len(dev))
			for k := range dev {
				keys = append(keys, k)
			}
			sort.Strings(keys)
			info.DeviceHooks = keys
		}
	}

	if asJSON {
		enc, err := json.MarshalIndent(info, "", "  ")
		if err != nil {
			return err
		}
		fmt.Fprintln(out, string(enc))
		return nil
	}

	fmt.Fprintf(out, "id: %s\n", info.ID)
	fmt.Fprintf(out, "root: %s\n", info.Root)
	fmt.Fprintf(out, "schema_version: %d\n", info.SchemaVersion)
	if info.BoardProfile != "" {
		fmt.Fprintf(out, "board_profile: %s\n", info.BoardProfile)
	}
	if len(info.Components) > 0 {
		roles := make([]string, 0, len(info.Components))
		for r := range info.Components {
			roles = append(roles, r)
		}
		sort.Strings(roles)
		parts := make([]string, 0, len(roles))
		for _, r := range roles {
			c := info.Components[r]
			status := "ok"
			if !c.Initialized {
				status = "missing"
			}
			parts = append(parts, fmt.Sprintf("%s=%s(%s)", r, c.Path, status))
		}
		fmt.Fprintf(out, "components: %s\n", strings.Join(parts, ", "))
	}
	if len(info.Hardware) > 0 {
		keys := make([]string, 0, len(info.Hardware))
		for k := range info.Hardware {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		parts := make([]string, 0, len(keys))
		for _, k := range keys {
			parts = append(parts, fmt.Sprintf("%s=%v", k, info.Hardware[k]))
		}
		if info.WireCount != nil {
			parts = append(parts, fmt.Sprintf("wires=%d", *info.WireCount))
		}
		fmt.Fprintf(out, "hardware: %s\n", strings.Join(parts, ", "))
	}
	simParts := []string{}
	if info.Simulators.Local {
		simParts = append(simParts, "local")
	}
	if len(info.Simulators.Declared) > 0 {
		names := make([]string, 0, len(info.Simulators.Declared))
		for n := range info.Simulators.Declared {
			names = append(names, n)
		}
		sort.Strings(names)
		for _, n := range names {
			simParts = append(simParts, fmt.Sprintf("%s(%s)", n, info.Simulators.Declared[n]))
		}
	}
	if len(simParts) > 0 {
		fmt.Fprintf(out, "simulators: %s\n", strings.Join(simParts, ", "))
	}
	if len(info.BuildProfiles) > 0 {
		keys := make([]string, 0, len(info.BuildProfiles))
		for k := range info.BuildProfiles {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		parts := make([]string, 0, len(keys))
		for _, k := range keys {
			parts = append(parts, fmt.Sprintf("%s=%v", k, info.BuildProfiles[k]))
		}
		fmt.Fprintf(out, "build_profiles: %s\n", strings.Join(parts, ", "))
	}
	if info.BuildRuntime != "" {
		fmt.Fprintf(out, "build_runtime: %s\n", info.BuildRuntime)
	}
	if len(info.DeviceHooks) > 0 {
		fmt.Fprintf(out, "device_hooks: %s\n", strings.Join(info.DeviceHooks, ", "))
	}
	return nil
}

func splitConfigPath(path string) ([]string, error) {
	if path == "" {
		return nil, fmt.Errorf("config key path cannot be empty")
	}
	parts := strings.Split(path, ".")
	for _, p := range parts {
		if strings.TrimSpace(p) == "" {
			return nil, fmt.Errorf("invalid config key path %q", path)
		}
	}
	return parts, nil
}

func getConfigValue(obj map[string]any, parts []string) (any, bool) {
	var cur any = obj
	for _, p := range parts {
		m, ok := cur.(map[string]any)
		if !ok {
			return nil, false
		}
		next, exists := m[p]
		if !exists {
			return nil, false
		}
		cur = next
	}
	return cur, true
}

func setConfigValue(obj map[string]any, parts []string, value any) error {
	cur := obj
	for i := 0; i < len(parts)-1; i++ {
		seg := parts[i]
		next, exists := cur[seg]
		if !exists {
			child := make(map[string]any)
			cur[seg] = child
			cur = child
			continue
		}
		child, ok := next.(map[string]any)
		if !ok {
			return fmt.Errorf("cannot descend into non-object key %q", strings.Join(parts[:i+1], "."))
		}
		cur = child
	}
	cur[parts[len(parts)-1]] = value
	return nil
}

func unsetConfigValue(obj map[string]any, parts []string) error {
	cur := obj
	for i := 0; i < len(parts)-1; i++ {
		next, exists := cur[parts[i]]
		if !exists {
			return fmt.Errorf("key not found: %s", strings.Join(parts, "."))
		}
		child, ok := next.(map[string]any)
		if !ok {
			return fmt.Errorf("key not found: %s", strings.Join(parts, "."))
		}
		cur = child
	}
	leaf := parts[len(parts)-1]
	if _, exists := cur[leaf]; !exists {
		return fmt.Errorf("key not found: %s", strings.Join(parts, "."))
	}
	delete(cur, leaf)
	return nil
}

func runProductConfig(root string, args []string, out io.Writer) error {
	if len(args) == 0 || args[0] == "--help" || args[0] == "-h" {
		fmt.Fprintln(out, "Usage: evv product [--root DIR] config <show [--key PATH] | set PATH VALUE [--json] | unset PATH>")
		return nil
	}
	op := args[0]
	args = args[1:]

	manifestPath, obj, err := loadRawProductMap(root)
	if err != nil {
		return err
	}

	switch op {
	case "show":
		key := ""
		for i := 0; i < len(args); i++ {
			a := args[i]
			switch {
			case a == "--key":
				if i+1 >= len(args) {
					return fmt.Errorf("--key requires a dot-separated key path")
				}
				i++
				key = args[i]
			case strings.HasPrefix(a, "--key="):
				key = strings.TrimPrefix(a, "--key=")
			default:
				return fmt.Errorf("unexpected argument %q for config show", a)
			}
		}
		if key == "" {
			encoded, err := json.MarshalIndent(obj, "", "  ")
			if err != nil {
				return err
			}
			fmt.Fprintln(out, string(encoded))
			return nil
		}
		parts, err := splitConfigPath(key)
		if err != nil {
			return err
		}
		val, found := getConfigValue(obj, parts)
		if !found {
			return fmt.Errorf("key not found: %s", key)
		}
		if s, ok := val.(string); ok {
			fmt.Fprintln(out, s)
			return nil
		}
		encoded, err := json.MarshalIndent(val, "", "  ")
		if err != nil {
			return err
		}
		fmt.Fprintln(out, string(encoded))
		return nil

	case "set":
		asJSON := false
		var pos []string
		for _, a := range args {
			if a == "--json" {
				asJSON = true
				continue
			}
			pos = append(pos, a)
		}
		if len(pos) != 2 {
			return fmt.Errorf("usage: evv product [--root DIR] config set PATH VALUE [--json]")
		}
		parts, err := splitConfigPath(pos[0])
		if err != nil {
			return err
		}
		var value any = pos[1]
		if asJSON {
			if err := json.Unmarshal([]byte(pos[1]), &value); err != nil {
				return fmt.Errorf("invalid JSON value: %w", err)
			}
		}
		if err := setConfigValue(obj, parts, value); err != nil {
			return err
		}
		if err := validateProductMap(obj); err != nil {
			return err
		}
		encoded, err := json.MarshalIndent(obj, "", "  ")
		if err != nil {
			return err
		}
		if err := writeSnapshot(manifestPath, string(encoded)+"\n"); err != nil {
			return err
		}
		fmt.Fprintf(out, "Updated %s\n", pos[0])
		return nil

	case "unset":
		if len(args) != 1 {
			return fmt.Errorf("usage: evv product [--root DIR] config unset PATH")
		}
		key := args[0]
		if protectedConfigKeys[key] {
			return fmt.Errorf("cannot unset required key %q", key)
		}
		parts, err := splitConfigPath(key)
		if err != nil {
			return err
		}
		if err := unsetConfigValue(obj, parts); err != nil {
			return err
		}
		if err := validateProductMap(obj); err != nil {
			return err
		}
		encoded, err := json.MarshalIndent(obj, "", "  ")
		if err != nil {
			return err
		}
		if err := writeSnapshot(manifestPath, string(encoded)+"\n"); err != nil {
			return err
		}
		fmt.Fprintf(out, "Removed %s\n", key)
		return nil

	default:
		return fmt.Errorf("unknown config action %q (expected show, set, or unset)", op)
	}
}
