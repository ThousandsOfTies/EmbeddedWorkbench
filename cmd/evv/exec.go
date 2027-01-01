package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
)

// exitError carries a child process exit code so main can propagate it verbatim.
type exitError struct {
	code int
}

func (e exitError) Error() string {
	return fmt.Sprintf("exit status %d", e.code)
}

func findPython() (string, error) {
	candidates := []string{"python3", "python"}
	if runtime.GOOS == "windows" {
		candidates = []string{"python", "python3"}
	}
	for _, name := range candidates {
		if path, err := exec.LookPath(name); err == nil {
			return path, nil
		}
	}
	return "", fmt.Errorf("python interpreter not found (%s)", strings.Join(candidates, ", "))
}

func isWorkbenchRoot(dir string) bool {
	if dir == "" {
		return false
	}
	info, err := os.Stat(filepath.Join(dir, "embedded_workbench", "__init__.py"))
	return err == nil && !info.IsDir()
}

func findWorkbenchRoot(productRoot string) string {
	var candidates []string
	if env := strings.TrimSpace(os.Getenv("EVV_WORKBENCH_ROOT")); env != "" {
		candidates = append(candidates, env)
	}
	if productRoot != "" {
		if abs, err := filepath.Abs(productRoot); err == nil {
			candidates = append(candidates, filepath.Join(filepath.Dir(abs), "EmbeddedWorkbench"))
			if isWorkbenchRoot(abs) {
				candidates = append(candidates, abs)
			}
		}
	}
	if exe, err := os.Executable(); err == nil {
		exeDir := filepath.Dir(exe)
		candidates = append(candidates, filepath.Dir(exeDir), exeDir)
	}
	for _, dir := range candidates {
		if abs, err := filepath.Abs(dir); err == nil && isWorkbenchRoot(abs) {
			return abs
		}
	}
	return ""
}

func withWorkbenchEnv(productRoot string, extra map[string]string) []string {
	env := os.Environ()
	overrides := make(map[string]string, len(extra)+2)
	for k, v := range extra {
		overrides[k] = v
	}

	if _, hasBytecode := os.LookupEnv("PYTHONDONTWRITEBYTECODE"); !hasBytecode {
		if _, set := overrides["PYTHONDONTWRITEBYTECODE"]; !set {
			overrides["PYTHONDONTWRITEBYTECODE"] = "1"
		}
	}

	if wb := findWorkbenchRoot(productRoot); wb != "" {
		current := os.Getenv("PYTHONPATH")
		parts := filepath.SplitList(current)
		already := false
		for _, p := range parts {
			if p == "" {
				continue
			}
			if absP, err := filepath.Abs(p); err == nil {
				if samePath(absP, wb) {
					already = true
					break
				}
			}
		}
		if !already {
			if current == "" {
				overrides["PYTHONPATH"] = wb
			} else {
				overrides["PYTHONPATH"] = wb + string(os.PathListSeparator) + current
			}
		}
	}

	result := make([]string, 0, len(env)+len(overrides))
	for _, entry := range env {
		key, _, _ := strings.Cut(entry, "=")
		matched := false
		for ok := range overrides {
			if envKeyEqual(key, ok) {
				matched = true
				break
			}
		}
		if !matched {
			result = append(result, entry)
		}
	}
	for k, v := range overrides {
		result = append(result, k+"="+v)
	}
	return result
}

func envKeyEqual(a, b string) bool {
	if runtime.GOOS == "windows" {
		return strings.EqualFold(a, b)
	}
	return a == b
}

func samePath(a, b string) bool {
	ca, cb := filepath.Clean(a), filepath.Clean(b)
	if ra, err := filepath.EvalSymlinks(ca); err == nil {
		ca = ra
	}
	if rb, err := filepath.EvalSymlinks(cb); err == nil {
		cb = rb
	}
	if runtime.GOOS == "windows" {
		return strings.EqualFold(ca, cb)
	}
	return ca == cb
}

func runCommand(command []string, cwd string, env []string, out, errOut io.Writer) error {
	if len(command) == 0 {
		return fmt.Errorf("empty command")
	}
	cmd := exec.Command(command[0], command[1:]...)
	if cwd != "" {
		cmd.Dir = cwd
	}
	if env != nil {
		cmd.Env = env
	}
	cmd.Stdin = os.Stdin
	cmd.Stdout = out
	cmd.Stderr = errOut
	err := cmd.Run()
	if err == nil {
		return nil
	}
	var ee *exec.ExitError
	if errors.As(err, &ee) {
		return exitError{code: ee.ExitCode()}
	}
	if errors.Is(err, exec.ErrNotFound) || errors.Is(err, os.ErrNotExist) {
		fmt.Fprintf(errOut, "evv: command not found: %s\n", command[0])
		return exitError{code: 127}
	}
	fmt.Fprintf(errOut, "evv: %v\n", err)
	return exitError{code: 126}
}

func runPythonWorkbench(productRoot string, args []string, extraEnv map[string]string, out, errOut io.Writer) error {
	py, err := findPython()
	if err != nil {
		return err
	}
	wb := findWorkbenchRoot(productRoot)
	if wb == "" {
		return fmt.Errorf("cannot locate EmbeddedWorkbench Python package; set EVV_WORKBENCH_ROOT")
	}
	full := append([]string{py, "-B", "-m", "embedded_workbench"}, args...)
	return runCommand(full, productRoot, withWorkbenchEnv(productRoot, extraEnv), out, errOut)
}
