package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

const createHelp = `Usage: evv product create DIR [--id ID] [--app URL] [--board URL] [--tools URL]

Create a new Git repository on main. DIR must not exist.
The default ID is the lower-case directory name without an initial Evv.
Only supplied component URLs are fetched and added as Git submodules.
No initial commit or push is made.
`

func createProduct(root string, args []string, out io.Writer) error {
	flags := flag.NewFlagSet("product create", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	id := flags.String("id", "", "Product ID")
	parts := []struct {
		role, path string
		url        *string
	}{
		{"application", "repos/app", flags.String("app", "", "App repository")},
		{"board", "repos/board", flags.String("board", "", "Board repository")},
		{"tools", "repos/tools", flags.String("tools", "", "Tools repository")},
	}
	// Accept the directory first, or use the common product --root DIR option.
	if root == "" && len(args) > 0 && !strings.HasPrefix(args[0], "-") {
		root, args = args[0], args[1:]
	}
	if err := flags.Parse(args); err != nil {
		if err == flag.ErrHelp {
			fmt.Fprint(out, createHelp)
			return nil
		}
		return err
	}
	if root == "" && flags.NArg() == 1 {
		root = flags.Arg(0)
	} else if root == "" || flags.NArg() != 0 {
		return fmt.Errorf("specify one new directory. See 'evv product create --help'")
	}
	root = filepath.Clean(root)
	if *id == "" {
		*id = strings.ToLower(strings.TrimPrefix(filepath.Base(root), "Evv"))
	}
	if strings.TrimSpace(*id) == "" || *id == "." || *id == ".." || strings.ContainsAny(*id, "/\\\r\n") {
		return fmt.Errorf("invalid Product ID %q", *id)
	}
	components := make(map[string]string)
	for _, part := range parts {
		components[part.role] = part.path
		if strings.HasPrefix(*part.url, "-") {
			return fmt.Errorf("invalid %s repository %q", part.role, *part.url)
		}
	}

	git, err := exec.LookPath("git")
	if err != nil {
		return fmt.Errorf("creating a Product requires Git: %w", err)
	}
	// Claim the destination exclusively, including when it is an empty folder.
	if err := os.Mkdir(root, 0755); err != nil {
		return err
	}
	// Git hooks can pass through the invoking repository's index and work tree.
	// Let Git discover its own paths inside the new directory.
	runGit := func(args ...string) error {
		cmd := exec.Command(git, args...)
		cmd.Dir = root
		for _, entry := range cmd.Environ() {
			key, _, _ := strings.Cut(entry, "=")
			switch strings.ToUpper(key) {
			case "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES":
				continue
			}
			cmd.Env = append(cmd.Env, entry)
		}
		if log, err := cmd.CombinedOutput(); err != nil {
			return fmt.Errorf("git %s failed in %s: %w\n%s", args[0], root, err, strings.TrimSpace(string(log)))
		}
		return nil
	}
	if err := runGit("init", "-b", "main"); err != nil {
		return err
	}
	if err := writeTemplate(root, *id, components); err != nil {
		return err
	}
	for _, part := range parts {
		if *part.url != "" {
			if err := runGit("submodule", "add", "--", *part.url, part.path); err != nil {
				return err
			}
		}
	}
	fmt.Fprintf(out, "Created Product %s in %s\n", *id, root)
	for _, part := range parts {
		if *part.url == "" {
			fmt.Fprintf(out, "Add %s to %s\n", part.role, part.path)
		}
	}
	fmt.Fprintln(out, "Define wiring in hardware/connections.csv and add Product code under src/.")
	return nil
}

func writeTemplate(root, id string, components map[string]string) error {
	const wiring = "hardware/connections.csv"
	manifest, err := json.MarshalIndent(map[string]any{
		"schema_version": 1,
		"id":             id,
		"components":     components,
		"hardware":       map[string]string{"connections": wiring},
	}, "", "  ")
	if err != nil {
		return err
	}
	// Leave submodule destinations absent so git submodule add can populate them.
	for _, dir := range []string{"hardware", "src", "repos"} {
		if err := os.Mkdir(filepath.Join(root, dir), 0755); err != nil {
			return err
		}
	}
	for name, data := range map[string]string{
		"product.json": string(manifest) + "\n",
		wiring:         "source,source_pin,target,target_pin,signal\n",
		"src/.gitkeep": "",
		".gitignore":   "/.evv/\n__pycache__/\n",
	} {
		if err := os.WriteFile(filepath.Join(root, name), []byte(data), 0644); err != nil {
			return err
		}
	}
	return nil
}
