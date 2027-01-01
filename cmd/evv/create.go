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

const createHelp = `Usage: evv product create DIR [options]

Create a new Git repository on main. DIR must not exist.
The default ID is the lower-case directory name without an initial Evv.
Only supplied component URLs are fetched and added as Git submodules.
No initial commit or push is made.

Options:
  --id ID                      Product ID
  --app URL                    Application Git repository URL
  --board URL                  Board Git repository URL
  --tools URL                  Tools Git repository URL
  --board-profile NAME         board_profile value in product.json
  --onboard                    Use onboard hardware wiring (no connections.csv)
  --simulator NAME             Declare evv.simulators.<NAME>
  --simulator-profile NAME     Profile value for --simulator
  --target-profile NAME        evv.build_profiles.target value
  --sim-profile NAME           evv.build_profiles.simulation value
  --runtime NAME               evv.build_runtime value (e.g. wslc)
`

type createOptions struct {
	id               string
	boardProfile     string
	onboard          bool
	simulator        string
	simulatorProfile string
	targetProfile    string
	simProfile       string
	runtime          string
}

func createProduct(root string, args []string, out io.Writer) error {
	flags := flag.NewFlagSet("product create", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	id := flags.String("id", "", "Product ID")
	boardProfile := flags.String("board-profile", "", "Board profile name")
	onboard := flags.Bool("onboard", false, "Use onboard hardware wiring")
	simulator := flags.String("simulator", "", "Simulator name")
	simulatorProfile := flags.String("simulator-profile", "", "Simulator profile name")
	targetProfile := flags.String("target-profile", "", "Target build profile")
	simProfile := flags.String("sim-profile", "", "Simulation build profile")
	runtime := flags.String("runtime", "", "Build runtime")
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
	if (*simulator == "") != (*simulatorProfile == "") {
		return fmt.Errorf("--simulator and --simulator-profile must be specified together")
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
	opts := createOptions{
		id:               *id,
		boardProfile:     *boardProfile,
		onboard:          *onboard,
		simulator:        *simulator,
		simulatorProfile: *simulatorProfile,
		targetProfile:    *targetProfile,
		simProfile:       *simProfile,
		runtime:          *runtime,
	}
	if err := writeTemplate(root, opts, components); err != nil {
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
	if *onboard {
		fmt.Fprintln(out, "Onboard hardware wiring selected; add Product code under src/.")
	} else {
		fmt.Fprintln(out, "Define wiring in hardware/connections.csv and add Product code under src/.")
	}
	return nil
}

func writeTemplate(root string, opts createOptions, components map[string]string) error {
	const wiring = "hardware/connections.csv"
	manifestMap := map[string]any{
		"schema_version": 1,
		"id":             opts.id,
		"components":     components,
	}
	if opts.boardProfile != "" {
		manifestMap["board_profile"] = opts.boardProfile
	}
	if opts.onboard {
		manifestMap["hardware"] = map[string]any{"onboard": true}
	} else {
		manifestMap["hardware"] = map[string]string{"connections": wiring}
	}
	evvMap := map[string]any{}
	if opts.simulator != "" {
		evvMap["simulators"] = map[string]any{
			opts.simulator: map[string]string{"profile": opts.simulatorProfile},
		}
	}
	if opts.targetProfile != "" || opts.simProfile != "" {
		bp := map[string]string{}
		if opts.targetProfile != "" {
			bp["target"] = opts.targetProfile
		}
		if opts.simProfile != "" {
			bp["simulation"] = opts.simProfile
		}
		evvMap["build_profiles"] = bp
	}
	if opts.runtime != "" {
		evvMap["build_runtime"] = opts.runtime
	}
	if len(evvMap) > 0 {
		manifestMap["evv"] = evvMap
	}

	manifest, err := json.MarshalIndent(manifestMap, "", "  ")
	if err != nil {
		return err
	}
	dirs := []string{"src", "repos"}
	if !opts.onboard {
		dirs = append([]string{"hardware"}, dirs...)
	}
	// Leave submodule destinations absent so git submodule add can populate them.
	for _, dir := range dirs {
		if err := os.Mkdir(filepath.Join(root, dir), 0755); err != nil {
			return err
		}
	}
	files := map[string]string{
		"product.json": string(manifest) + "\n",
		"src/.gitkeep": "",
		".gitignore":   "/.evv/\n__pycache__/\n",
	}
	if !opts.onboard {
		files[wiring] = "source,source_pin,target,target_pin,signal\n"
	}
	for name, data := range files {
		if err := os.WriteFile(filepath.Join(root, name), []byte(data), 0644); err != nil {
			return err
		}
	}
	return nil
}
