package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"strings"
)

func validSimOperation(op string) bool {
	switch op {
	case "list", "build", "run", "start", "status", "stop", "logs", "test":
		return true
	default:
		return false
	}
}

func runSimArgs(root string, args []string, out, errOut io.Writer) error {
	simulator := "local"
	op := ""
	var rest []string
	afterDash := false
	for i := 0; i < len(args); i++ {
		a := args[i]
		if afterDash {
			rest = append(rest, a)
			continue
		}
		if a == "--" {
			afterDash = true
			continue
		}
		if a == "--simulator" {
			if i+1 >= len(args) {
				return fmt.Errorf("--simulator requires a name")
			}
			i++
			simulator = args[i]
			continue
		}
		if strings.HasPrefix(a, "--simulator=") {
			simulator = strings.TrimPrefix(a, "--simulator=")
			if simulator == "" {
				return fmt.Errorf("--simulator requires a name")
			}
			continue
		}
		if op == "" {
			if a == "--help" || a == "-h" {
				fmt.Fprintf(out, "Usage: evv sim [--root DIR] <action> [--simulator NAME]\nActions: %s\n", simActions)
				return nil
			}
			op = a
			continue
		}
		rest = append(rest, a)
	}
	if op == "" {
		fmt.Fprintf(out, "Usage: evv sim [--root DIR] <action> [--simulator NAME]\nActions: %s\n", simActions)
		return nil
	}
	if !validSimOperation(op) {
		return fmt.Errorf("unknown sim action %q. See 'evv sim --help'", op)
	}
	if op == "list" && len(rest) != 0 {
		return fmt.Errorf("usage: evv sim [--root DIR] list")
	}
	return runSim(root, op, simulator, rest, out, errOut)
}

// Listing reads declarations only. It never executes Product hooks or starts a VM.
func listSimulators(root string, out io.Writer) error {
	if root == "" {
		root = "."
	}
	data, err := os.ReadFile(filepath.Join(root, "product.json"))
	if err != nil {
		return err
	}
	var product struct {
		SchemaVersion int `json:"schema_version"`
		Evv           struct {
			Simulator  map[string]json.RawMessage
			Simulators map[string]struct{ Profile string }
		}
	}
	if err := json.Unmarshal(bytes.TrimPrefix(data, []byte{0xef, 0xbb, 0xbf}), &product); err != nil {
		return fmt.Errorf("product.json: %w", err)
	}
	if product.SchemaVersion != 1 {
		return fmt.Errorf("unsupported product.json schema_version %d", product.SchemaVersion)
	}
	if len(product.Evv.Simulator) != 0 {
		fmt.Fprintln(out, "local (default)  Product simulator")
	}
	if vm, ok := product.Evv.Simulators["openvmm"]; ok {
		if strings.TrimSpace(vm.Profile) == "" {
			return fmt.Errorf("invalid OpenVMM simulator profile declaration")
		}
		fmt.Fprintln(out, "openvmm (experimental, Windows ARM64) ", vm.Profile)
	}
	if renode, ok := product.Evv.Simulators["renode"]; ok {
		if strings.TrimSpace(renode.Profile) == "" {
			return fmt.Errorf("invalid Renode simulator profile declaration")
		}
		fmt.Fprintln(out, "renode ", renode.Profile)
	}
	return nil
}

func validateHealthURL(raw string) error {
	parsed, err := url.Parse(raw)
	if err != nil || parsed.Scheme != "http" || parsed.Hostname() != "127.0.0.1" || parsed.Port() == "" {
		return fmt.Errorf("simulator health_url must use http://127.0.0.1:<port>")
	}
	return nil
}

func simulationServices(root string, settings map[string]json.RawMessage) (string, map[string]string, error) {
	rawServices, hasServices := settings["services"]
	rawHealthSvc, hasHealthSvc := settings["health_service"]
	rawHealthURL, hasHealthURL := settings["health_url"]

	if !hasServices && !hasHealthSvc {
		if hasHealthURL {
			var u string
			if err := json.Unmarshal(rawHealthURL, &u); err != nil {
				return "", nil, fmt.Errorf("invalid simulator health_url")
			}
			return u, nil, nil
		}
		return "", nil, nil
	}
	if hasHealthURL {
		return "", nil, fmt.Errorf("use health_service with a service dictionary, not health_url")
	}

	servicesFile := ""
	if envVal := os.Getenv("EVV_SERVICES"); envVal != "" {
		servicesFile = envVal
	} else if hasServices {
		var rel string
		if err := json.Unmarshal(rawServices, &rel); err != nil || rel == "" {
			return "", nil, fmt.Errorf("invalid simulator services declaration")
		}
		p, err := productPath(root, rel)
		if err != nil {
			return "", nil, err
		}
		servicesFile = p
	}
	resolvedPath, entries, err := loadServices(servicesFile)
	if err != nil {
		return "", nil, err
	}
	healthURL := ""
	if hasHealthSvc {
		var name string
		if err := json.Unmarshal(rawHealthSvc, &name); err != nil || name == "" {
			return "", nil, fmt.Errorf("invalid simulator health_service declaration")
		}
		endpoint, err := resolveService(entries, name, []string{"http"})
		if err != nil {
			return "", nil, err
		}
		if err := validateHealthURL(endpoint); err != nil {
			return "", nil, err
		}
		healthURL = endpoint
	}
	return healthURL, map[string]string{"EVV_SERVICES": resolvedPath}, nil
}

func runSim(root, operation, simulator string, args []string, out, errOut io.Writer) error {
	if root == "" {
		root = "."
	}
	absRoot, err := filepath.Abs(root)
	if err != nil {
		return err
	}
	if operation == "list" {
		return listSimulators(absRoot, out)
	}
	m, err := readProduct(absRoot)
	if err != nil {
		return err
	}
	if simulator == "" {
		simulator = "local"
	}

	var openvmmDeclared, renodeDeclared bool
	var renodeProfile string
	if m.Evv != nil {
		if _, ok := m.Evv.Simulators["openvmm"]; ok {
			openvmmDeclared = true
		}
		if r, ok := m.Evv.Simulators["renode"]; ok {
			renodeDeclared = true
			renodeProfile = r.Profile
		}
	}

	if simulator == "openvmm" && openvmmDeclared {
		pyArgs := []string{"sim", "--root", absRoot, "--simulator", "openvmm", operation}
		if len(args) > 0 {
			pyArgs = append(pyArgs, "--")
			pyArgs = append(pyArgs, args...)
		}
		return runPythonWorkbench(absRoot, pyArgs, nil, out, errOut)
	}
	if simulator == "renode" && renodeDeclared {
		if strings.TrimSpace(renodeProfile) == "" {
			return fmt.Errorf("invalid Renode simulator profile declaration")
		}
		simulator = "local"
	}
	if simulator != "local" {
		return fmt.Errorf("simulator %q is not available for this Product. See 'evv sim list'.", simulator)
	}

	if operation == "build" {
		cmd, err := productCommand(absRoot, "build", "simulation")
		if err != nil {
			return err
		}
		return runCommand(cmd, absRoot, withWorkbenchEnv(absRoot, nil), out, errOut)
	}

	if m.Evv == nil || len(m.Evv.Simulator) == 0 {
		return fmt.Errorf("no local simulator declared for this Product")
	}
	settings := m.Evv.Simulator
	if (operation == "status" || operation == "stop" || operation == "logs") && !hasRaw(settings[operation]) && len(args) > 0 {
		return fmt.Errorf("sim %s takes no arguments", operation)
	}
	if (operation == "stop" || operation == "logs") && !hasRaw(settings[operation]) {
		return runPythonWorkbench(absRoot, []string{"sim", "--root", absRoot, operation}, nil, out, errOut)
	}

	_, extraEnv, err := simulationServices(absRoot, settings)
	if err != nil {
		return err
	}
	if rawHook, ok := settings[operation]; ok && hasRaw(rawHook) {
		cmd, err := hookCommand(absRoot, rawHook)
		if err != nil {
			return err
		}
		cmd = append(cmd, args...)
		return runCommand(cmd, absRoot, withWorkbenchEnv(absRoot, extraEnv), out, errOut)
	}
	if operation == "test" {
		return fmt.Errorf("no simulator test declared for this Product")
	}
	pyArgs := []string{"sim", "--root", absRoot, operation}
	if len(args) > 0 {
		pyArgs = append(pyArgs, "--")
		pyArgs = append(pyArgs, args...)
	}
	return runPythonWorkbench(absRoot, pyArgs, extraEnv, out, errOut)
}
