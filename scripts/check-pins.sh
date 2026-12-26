#!/usr/bin/env bash
# Turbo 2.11 requires a packageManager declaration to discover bun workspaces
# in run mode; mise.toml remains the install-time source. Guard the mirror:
# fail if devEngines bun version drifts from the mise bun pin.
# Also guard the Docker base images: Dockerfile.web bun must equal mise's bun
# pin, and Dockerfile.api python major.minor must equal apps/api/.python-version.
set -euo pipefail
cd "$(dirname "$0")/.."
mise_bun="$(sed -n 's/^bun = "\(.*\)"/\1/p' mise.toml)"
declared_bun="$(python3 -c "import json; print(json.load(open('package.json'))['devEngines']['packageManager']['version'])")"
if [ "$mise_bun" != "$declared_bun" ]; then
	echo "bun pin drift: mise.toml=$mise_bun devEngines=$declared_bun" >&2
	exit 1
fi
web_bun="$(sed -n 's/^FROM oven\/bun:\([^@ ]*\).*/\1/p' infra/Dockerfile.web | head -1)"
if [ "$mise_bun" != "$web_bun" ]; then
	echo "bun pin drift: mise.toml=$mise_bun Dockerfile.web=$web_bun" >&2
	exit 1
fi
api_py="$(tr -d '[:space:]' < apps/api/.python-version)"
docker_py="$(sed -n 's/^FROM python:\([0-9]*\.[0-9]*\).*/\1/p' infra/Dockerfile.api | head -1)"
if [ "$api_py" != "$docker_py" ]; then
	echo "python pin drift: .python-version=$api_py Dockerfile.api=$docker_py" >&2
	exit 1
fi
echo "pins in sync (bun $mise_bun, python $api_py)."
