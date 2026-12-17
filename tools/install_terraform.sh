#!/usr/bin/env bash
# Install the Terraform version from .terraform-version on a Linux runner (GitHub-hosted).
# The zip is accepted only if its SHA-256 equals the pinned value in tools/terraform.sha256.
# Used instead of hashicorp/setup-terraform in the jobs that assume an AWS role (PLAN.md decisions D1
# and D4): those jobs run only actions/checkout and actions/setup-python, and the download runs in a
# step before oidc_env.sh, without AWS credentials. The check job of terraform.yml, which has no AWS
# access, still uses the setup action.
set -euo pipefail

cd "$(dirname "$0")/.."
version="$(tr -d '[:space:]' < .terraform-version)"
case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  aarch64 | arm64) arch=arm64 ;;
  *) echo "install_terraform: unsupported machine $(uname -m)" >&2; exit 1 ;;
esac
zip="terraform_${version}_linux_${arch}.zip"
expected="$(awk -v f="$zip" '$2 == f { print $1 }' tools/terraform.sha256)"
if [ -z "$expected" ]; then
  echo "install_terraform: no pinned SHA-256 for $zip in tools/terraform.sha256" >&2
  exit 1
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$work/$zip" \
  "https://releases.hashicorp.com/terraform/${version}/${zip}"
echo "$expected  $work/$zip" | sha256sum -c --quiet -

bin="${RUNNER_TEMP:-$HOME}/terraform-bin"
mkdir -p "$bin"
if command -v unzip > /dev/null; then
  unzip -q -o "$work/$zip" terraform -d "$bin"
else
  python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract("terraform", sys.argv[2])' "$work/$zip" "$bin"
fi
chmod 0755 "$bin/terraform"

if [ -n "${GITHUB_PATH:-}" ]; then
  echo "$bin" >> "$GITHUB_PATH"
fi
"$bin/terraform" version | head -n 1
