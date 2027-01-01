// Command evv is the standalone Evv CLI.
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

var version = "dev"

const usage = `Usage: evv <command> [options]

  product create DIR [options]                 Create a new Product repository
  product [--root DIR] <action>                 Product and hardware
  sim [--root DIR] <action> [--simulator NAME]  Simulation
  services                                      Named endpoints (TODO)
  test -- COMMAND                               Local test (TODO)
  --version                                     CLI version and platform

Run 'evv product --help' or 'evv sim --help' for actions.
`

const productActions = "create validate build deploy start status logs test stop"
const simActions = "list build run start status logs test stop"

func main() {
	if err := run(os.Args[1:], os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "evv:", err)
		os.Exit(2)
	}
}

func run(args []string, out io.Writer) error {
	if len(args) == 0 {
		fmt.Fprint(out, usage)
		return nil
	}
	group := args[0]
	var actions string
	switch group {
	case "--help", "-h", "help":
		fmt.Fprint(out, usage)
		return nil
	case "--version", "version":
		fmt.Fprintf(out, "evv %s (%s/%s)\n", version, runtime.GOOS, runtime.GOARCH)
		return nil
	case "product":
		actions = productActions
	case "sim":
		actions = simActions
	case "services", "test":
		return pending(group)
	default:
		return fmt.Errorf("unknown command %q. See 'evv --help'", group)
	}

	root := ""
	args = args[1:]
	if len(args) > 0 && args[0] == "--root" {
		if len(args) < 2 || args[1] == "" || strings.HasPrefix(args[1], "-") {
			return fmt.Errorf("--root requires a Product directory")
		}
		root, args = args[1], args[2:]
	}
	if len(args) == 0 || args[0] == "--help" || args[0] == "-h" {
		fmt.Fprintf(out, "Usage: evv %s [--root DIR] <action>\nActions: %s\n", group, actions)
		fmt.Fprintln(out, "Available in this preview: 'evv product create' and 'evv sim list'. Other actions are TODO.")
		return nil
	}
	action := args[0]
	if group == "product" && action == "create" {
		return createProduct(root, args[1:], out)
	}
	if group == "sim" && action == "list" {
		if len(args) != 1 {
			return fmt.Errorf("usage: evv sim [--root DIR] list")
		}
		return listSimulators(root, out)
	}
	for _, name := range strings.Fields(actions) {
		if action == name {
			return pending(group + " " + action)
		}
	}
	return fmt.Errorf("unknown %s action %q. See 'evv %s --help'", group, action, group)
}

func pending(command string) error {
	// TODO: Implement the remaining Product, simulator, service and test operations.
	return fmt.Errorf("TODO: 'evv %s' is not implemented in the standalone CLI", command)
}

// Listing reads declarations only. It never executes Product hooks or starts a VM.
func listSimulators(root string, out io.Writer) error {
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
		fmt.Fprintln(out, "openvmm (experimental, Windows ARM64) ", vm.Profile)
	}
	if renode, ok := product.Evv.Simulators["renode"]; ok {
		fmt.Fprintln(out, "renode ", renode.Profile)
	}
	return nil
}
