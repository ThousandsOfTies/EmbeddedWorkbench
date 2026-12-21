#!/bin/sh
# Install a trusted, locally built or verified Evv binary.
set -eu
src=${1:?usage: install.sh /path/to/evv}
case "$src" in /*) ;; *) src="$PWD/$src" ;; esac
os=$(uname -s | tr '[:upper:]' '[:lower:]')
case $(uname -m) in
    arm64|aarch64) arch=arm64 ;;
    x86_64) arch=amd64 ;;
    *) echo "Unsupported CPU" >&2; exit 1 ;;
esac
version=$("$src" --version)
case "$version" in
    "evv "*" ($os/$arch)") ;;
    *) echo "Expected an Evv binary for $os/$arch" >&2; exit 1 ;;
esac
dir="$HOME/.local/bin"
mkdir -p "$dir"
if ! [ "$src" -ef "$dir/evv" ]; then
    install -m 755 "$src" "$dir/evv"
fi
"$dir/evv" --version
echo "Installed $dir/evv"
case ":${PATH}:" in
    *":$dir:"*) ;;
    *) echo 'Add to your shell profile: export PATH="$HOME/.local/bin:$PATH"' ;;
esac
