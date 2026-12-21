---
name: evv-setup
description: Install or update the standalone Go Evv CLI for the current user on Windows, Linux, WSL or macOS, and verify the command.
---

1. Identify the OS and architecture of the shell that will run Evv. Treat WSL as Linux. Check the existing command and its location. Keep the user's existing Products and Python environments intact.
2. Use a trusted standalone binary supplied by the user or built from their EmbeddedWorkbench checkout. The preview has no published release assets. For a source build with Go 1.22+ available, run `go build -trimpath -o dist/evv.exe ./cmd/evv` from the checkout on Windows (use `dist/evv` on Unix). If neither a trusted binary nor a build is available, report the missing prerequisite. Do not install a language runtime or download arbitrary binaries.
3. Use the installer relative to this skill's directory. On Windows run `& ./scripts/install.ps1 -BinaryPath <path-to-evv.exe>`. On Linux, WSL and macOS run `sh ./scripts/install.sh <path-to-evv>`. Use absolute paths when working in another directory.
4. Check the installed path with `--version` and `--help`. Confirm that the shell resolves `evv` to that path or explain the PATH refresh needed. Report any collision with an existing command. Product builds, simulator startup and hardware access are outside setup.
