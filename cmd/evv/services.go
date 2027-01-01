package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

var (
	serviceNameRE  = regexp.MustCompile(`^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$`)
	headerReplacer = strings.NewReplacer(".", "_", "-", "_")
	allowedSchemes = map[string]bool{
		"tcp":   true,
		"http":  true,
		"https": true,
		"ws":    true,
		"wss":   true,
	}
)

func registryPath(explicit string) (string, error) {
	value := explicit
	if value == "" {
		value = os.Getenv("EVV_SERVICES")
	}
	if value == "" {
		return "", fmt.Errorf("specify a services.json file or set EVV_SERVICES")
	}
	return filepath.Abs(value)
}

func validateServiceEntry(name, endpoint string) error {
	if !serviceNameRE.MatchString(name) {
		return fmt.Errorf("invalid service name: %q", name)
	}
	if endpoint == "" {
		return fmt.Errorf("invalid endpoint for %s", name)
	}
	for i := 0; i < len(endpoint); i++ {
		c := endpoint[i]
		if c < '!' || c > '~' || c == '\\' || c == '?' || c == '#' || c == '"' {
			return fmt.Errorf("invalid endpoint for %s", name)
		}
	}
	parsed, err := url.Parse(endpoint)
	if err != nil {
		return fmt.Errorf("invalid endpoint for %s", name)
	}
	scheme := strings.ToLower(parsed.Scheme)
	if !allowedSchemes[scheme] || !strings.HasPrefix(endpoint, scheme+"://") {
		return fmt.Errorf("invalid endpoint for %s", name)
	}
	if parsed.Hostname() == "" || parsed.User != nil {
		return fmt.Errorf("invalid endpoint for %s", name)
	}
	if strings.HasSuffix(parsed.Host, ":") {
		return fmt.Errorf("invalid endpoint for %s", name)
	}
	portStr := parsed.Port()
	if portStr != "" {
		port, err := strconv.Atoi(portStr)
		if err != nil || port < 1 || port > 65535 {
			return fmt.Errorf("invalid endpoint for %s", name)
		}
	}
	if scheme == "tcp" && (portStr == "" || parsed.Path != "") {
		return fmt.Errorf("invalid endpoint for %s", name)
	}
	return nil
}

func loadServices(explicit string) (string, map[string]string, error) {
	resolved, err := registryPath(explicit)
	if err != nil {
		return "", nil, err
	}
	raw, err := os.ReadFile(resolved)
	if err != nil {
		return "", nil, err
	}
	raw = bytes.TrimPrefix(raw, []byte{0xef, 0xbb, 0xbf})
	dec := json.NewDecoder(bytes.NewReader(raw))
	tok, err := dec.Token()
	if err != nil {
		return "", nil, fmt.Errorf("invalid service dictionary: %w", err)
	}
	delim, ok := tok.(json.Delim)
	if !ok || delim != '{' {
		return "", nil, fmt.Errorf("expected a nonempty object mapping service names to endpoints")
	}
	entries := make(map[string]string)
	for dec.More() {
		keyTok, err := dec.Token()
		if err != nil {
			return "", nil, fmt.Errorf("invalid service dictionary: %w", err)
		}
		key, ok := keyTok.(string)
		if !ok {
			return "", nil, fmt.Errorf("invalid service name token")
		}
		if _, dup := entries[key]; dup {
			return "", nil, fmt.Errorf("duplicate service name: %s", key)
		}
		var val any
		if err := dec.Decode(&val); err != nil {
			return "", nil, fmt.Errorf("invalid endpoint for %s: %w", key, err)
		}
		endpoint, ok := val.(string)
		if !ok {
			return "", nil, fmt.Errorf("invalid endpoint for %s", key)
		}
		if err := validateServiceEntry(key, endpoint); err != nil {
			return "", nil, err
		}
		entries[key] = endpoint
	}
	endTok, err := dec.Token()
	if err != nil {
		return "", nil, fmt.Errorf("invalid service dictionary: %w", err)
	}
	if endDelim, ok := endTok.(json.Delim); !ok || endDelim != '}' {
		return "", nil, fmt.Errorf("invalid service dictionary")
	}
	if _, err := dec.Token(); err != io.EOF {
		return "", nil, fmt.Errorf("unexpected trailing data in service dictionary")
	}
	if len(entries) == 0 {
		return "", nil, fmt.Errorf("expected a nonempty object mapping service names to endpoints")
	}
	return resolved, entries, nil
}

func resolveService(entries map[string]string, name string, schemes []string) (string, error) {
	endpoint, ok := entries[name]
	if !ok {
		return "", fmt.Errorf("unknown service: %s", name)
	}
	if len(schemes) > 0 {
		parsed, err := url.Parse(endpoint)
		if err != nil {
			return "", fmt.Errorf("invalid endpoint for %s", name)
		}
		if !slices.Contains(schemes, strings.ToLower(parsed.Scheme)) {
			return "", fmt.Errorf("expected %s service: %s", strings.Join(schemes, " or "), name)
		}
	}
	return endpoint, nil
}

func exportServices(entries map[string]string, names []string, format string) (string, error) {
	if len(names) == 0 {
		return "", fmt.Errorf("select one or more distinct service names")
	}
	seenNames := make(map[string]bool, len(names))
	for _, n := range names {
		if seenNames[n] {
			return "", fmt.Errorf("select one or more distinct service names")
		}
		seenNames[n] = true
	}
	switch format {
	case "web":
		pairs := make([][2]string, 0, len(names))
		for _, n := range names {
			endpoint, err := resolveService(entries, n, []string{"ws", "wss"})
			if err != nil {
				return "", err
			}
			pairs = append(pairs, [2]string{n, endpoint})
		}
		encoded, err := json.MarshalIndent(pairs, "", "  ")
		if err != nil {
			return "", err
		}
		return "// Generated by evv services. Do not edit.\n" +
			"const services = new Map(" + string(encoded) + ");\n" +
			"export function resolveService(name) {\n" +
			"  if (!services.has(name)) throw new Error('Unknown service: ' + name);\n" +
			"  return services.get(name);\n" +
			"}\n", nil
	case "header":
		lines := []string{"/* Generated by evv services. Do not edit. */", "#pragma once"}
		seenKeys := make(map[string]bool, len(names))
		for _, n := range names {
			endpoint, err := resolveService(entries, n, nil)
			if err != nil {
				return "", err
			}
			key := "EVV_SERVICE_" + headerReplacer.Replace(strings.ToUpper(n))
			if seenKeys[key] {
				return "", fmt.Errorf("ambiguous header identifier: %s", key)
			}
			seenKeys[key] = true
			quoted, err := json.Marshal(endpoint)
			if err != nil {
				return "", err
			}
			lines = append(lines, fmt.Sprintf("#define %s %s", key, string(quoted)))
		}
		return strings.Join(lines, "\n") + "\n", nil
	default:
		return "", fmt.Errorf("unknown export format: %s", format)
	}
}

func writeSnapshot(targetPath, content string) error {
	dir := filepath.Dir(targetPath)
	tmp, err := os.CreateTemp(dir, ".evv-tmp-*")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpName)
		}
	}()
	if _, err := tmp.WriteString(content); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmpName, targetPath); err != nil {
		return err
	}
	cleanup = false
	return nil
}

func runServices(args []string, out io.Writer) error {
	fileArg := ""
	if len(args) > 0 && (args[0] == "--help" || args[0] == "-h") {
		fmt.Fprintln(out, "Usage: evv services [--file PATH] <resolve|export> ...")
		return nil
	}
	if len(args) > 0 && args[0] == "--file" {
		if len(args) < 2 || args[1] == "" {
			return fmt.Errorf("--file requires a path")
		}
		fileArg, args = args[1], args[2:]
	} else if len(args) > 0 && strings.HasPrefix(args[0], "--file=") {
		fileArg = strings.TrimPrefix(args[0], "--file=")
		args = args[1:]
		if fileArg == "" {
			return fmt.Errorf("--file requires a path")
		}
	}
	if len(args) == 0 {
		return fmt.Errorf("usage: evv services [--file PATH] <resolve|export> ...")
	}
	op := args[0]
	args = args[1:]

	source, entries, err := loadServices(fileArg)
	if err != nil {
		return fmt.Errorf("services: %w", err)
	}

	switch op {
	case "resolve":
		name := ""
		scheme := ""
		for i := 0; i < len(args); i++ {
			a := args[i]
			switch {
			case a == "--scheme":
				if i+1 >= len(args) {
					return fmt.Errorf("services: --scheme requires a value")
				}
				i++
				scheme = strings.ToLower(args[i])
			case strings.HasPrefix(a, "--scheme="):
				scheme = strings.ToLower(strings.TrimPrefix(a, "--scheme="))
			case strings.HasPrefix(a, "-"):
				return fmt.Errorf("services: unknown flag %q", a)
			case name == "":
				name = a
			default:
				return fmt.Errorf("services: unexpected argument %q", a)
			}
		}
		if name == "" {
			return fmt.Errorf("services: usage: evv services [--file PATH] resolve NAME [--scheme tcp|ws|wss|http|https]")
		}
		var schemes []string
		if scheme != "" {
			if !allowedSchemes[scheme] {
				return fmt.Errorf("services: invalid scheme %q", scheme)
			}
			schemes = []string{scheme}
		}
		endpoint, err := resolveService(entries, name, schemes)
		if err != nil {
			return fmt.Errorf("services: %w", err)
		}
		fmt.Fprintln(out, endpoint)
		return nil

	case "export":
		format := ""
		output := ""
		var names []string
		for i := 0; i < len(args); i++ {
			a := args[i]
			switch {
			case a == "--format":
				if i+1 >= len(args) {
					return fmt.Errorf("services: --format requires a value")
				}
				i++
				format = args[i]
			case strings.HasPrefix(a, "--format="):
				format = strings.TrimPrefix(a, "--format=")
			case a == "--output":
				if i+1 >= len(args) {
					return fmt.Errorf("services: --output requires a path")
				}
				i++
				output = args[i]
			case strings.HasPrefix(a, "--output="):
				output = strings.TrimPrefix(a, "--output=")
			case strings.HasPrefix(a, "-"):
				return fmt.Errorf("services: unknown flag %q", a)
			default:
				names = append(names, a)
			}
		}
		if format == "" || output == "" || len(names) == 0 {
			return fmt.Errorf("services: usage: evv services [--file PATH] export --format header|web --output PATH NAME...")
		}
		absOut, err := filepath.Abs(output)
		if err != nil {
			return fmt.Errorf("services: %w", err)
		}
		if samePath(absOut, source) {
			return fmt.Errorf("services: cannot overwrite the service dictionary")
		}
		content, err := exportServices(entries, names, format)
		if err != nil {
			return fmt.Errorf("services: %w", err)
		}
		if err := writeSnapshot(absOut, content); err != nil {
			return fmt.Errorf("services: %w", err)
		}
		return nil

	default:
		return fmt.Errorf("services: unknown operation %q", op)
	}
}
