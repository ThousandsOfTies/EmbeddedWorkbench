// Command evv is the standalone Evv CLI.
package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"runtime"
	"strings"
)

var version = "dev"

const usage = `Usage: evv <command> [options]

  product create DIR [options]                 Create a new Product repository
  product [--root DIR] <action>                 Validate, build or operate a Product
  sim [--root DIR] <action> [--simulator NAME]  Build, run or test a simulator
  services [--file PATH] <resolve|export>       Look up or export named endpoints
  test -- COMMAND                               Run a local test command
  --version                                     CLI version and platform

Run 'evv product --help', 'evv sim --help' or 'evv services --help' for options.
`

const productActions = "create info config wiring validate build deploy start status logs test stop"
const simActions = "list build run start status logs test stop"

func main() {
	if err := runWithErr(os.Args[1:], os.Stdout, os.Stderr); err != nil {
		var ee exitError
		if errors.As(err, &ee) {
			os.Exit(ee.code)
		}
		fmt.Fprintln(os.Stderr, "evv:", err)
		os.Exit(2)
	}
}

func run(args []string, out io.Writer) error {
	return runWithErr(args, out, io.Discard)
}

func runWithErr(args []string, out, errOut io.Writer) error {
	if len(args) == 0 {
		fmt.Fprint(out, usage)
		return nil
	}
	group := args[0]
	switch group {
	case "--help", "-h", "help":
		fmt.Fprint(out, usage)
		return nil
	case "--version", "version":
		fmt.Fprintf(out, "evv %s (%s/%s)\n", version, runtime.GOOS, runtime.GOARCH)
		return nil
	case "services":
		return runServices(args[1:], out)
	case "test":
		cmd := args[1:]
		if len(cmd) > 0 && cmd[0] == "--" {
			cmd = cmd[1:]
		}
		if len(cmd) == 0 {
			return fmt.Errorf("provide a test command, for example: evv test -- python -m unittest")
		}
		return runCommand(cmd, "", os.Environ(), out, errOut)
	case "product", "sim":
		// handled below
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
	} else if len(args) > 0 && strings.HasPrefix(args[0], "--root=") {
		root = strings.TrimPrefix(args[0], "--root=")
		args = args[1:]
		if root == "" {
			return fmt.Errorf("--root requires a Product directory")
		}
	}

	if group == "sim" {
		return runSimArgs(root, args, out, errOut)
	}

	if len(args) == 0 || args[0] == "--help" || args[0] == "-h" {
		fmt.Fprintf(out, "Usage: evv product [--root DIR] <action>\nActions: %s\n", productActions)
		return nil
	}
	action := args[0]
	if action == "create" {
		return createProduct(root, args[1:], out)
	}
	return runProduct(root, action, args[1:], out, errOut)
}
