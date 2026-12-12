#!/usr/bin/env bash
# Turbo 2.11 requires a packageManager declaration to discover bun workspaces
# in run mode; mise.toml remains the install-time source. Guard the mirror:
# fail if devEngines bun version drifts from the mise bun pin.
set -euo pipefail
cd "$(dirname "$0")/.."
mise_bun="$(sed -n 's/^bun = "\(.*\)"/\1/p' mise.toml)"
declared_bun="$(python3 -c "import json; print(json.load(open('package.json'))['devEngines']['packageManager']['version'])")"
if [ "$mise_bun" != "$declared_bun" ]; then
	echo "bun pin drift: mise.toml=$mise_bun devEngines=$declared_bun" >&2
	exit 1
fi
echo "bun pin in sync ($mise_bun)."
