#!/usr/bin/env bash
set -euo pipefail

tailwind_version=4.3.5
case "$(uname -m)" in
    x86_64)
        tailwind_asset=tailwindcss-linux-x64
        tailwind_sha256=e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc
        ;;
    aarch64)
        tailwind_asset=tailwindcss-linux-arm64
        tailwind_sha256=ffcd0d21dbd7c605dc12743ff0c0b47debc963c86b399674084c1c8f2c96ecad
        ;;
    *)
        printf 'Unsupported Tailwind build architecture: %s\n' "$(uname -m)" >&2
        exit 1
        ;;
esac

tailwind_cli=$(mktemp)
trap 'rm -f -- "$tailwind_cli"' EXIT
curl --fail --silent --show-error --location --retry 3 --output "$tailwind_cli" \
    "https://github.com/tailwindlabs/tailwindcss/releases/download/v${tailwind_version}/${tailwind_asset}"
printf '%s  %s\n' "$tailwind_sha256" "$tailwind_cli" | sha256sum --check
chmod +x "$tailwind_cli"

for page in landing homepage auth deals profile; do
    "$tailwind_cli" --input "styles/$page.css" --output "static/css/$page-tailwind.css" --minify
    test -s "static/css/$page-tailwind.css"
done
