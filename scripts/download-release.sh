#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$script_dir/.." && pwd)"
manifest="$repo_root/releases/current-manifest.txt"
lock="$repo_root/releases/current.json"
destination="${1:-$repo_root/vendor/nv-uefi-unlocker}"

[[ -f "$manifest" ]] || { printf 'Missing %s\n' "$manifest" >&2; exit 1; }
[[ -f "$lock" ]] || { printf 'Missing %s\n' "$lock" >&2; exit 1; }

version="$(sed -n 's/.*"tag"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$lock" | head -n 1)"
[[ -n "$version" ]] || { printf 'Could not read tag from %s\n' "$lock" >&2; exit 1; }
base_url="https://github.com/physicsdolphin/nv-uefi-unlocker/releases/download/${version}"

mkdir -p "$destination"

fetch_verified() {
    local name="$1"
    local expected="$2"
    local target="$destination/$name"

    if [[ -f "$target" ]] && [[ "$(sha256sum "$target" | awk '{print $1}')" == "$expected" ]]; then
        printf 'OK (cached) %s\n' "$name"
        return 0
    fi

    rm -f "$target" "$target.part"
    printf 'Downloading %s\n' "$name"
    curl --fail --location --retry 3 --output "$target.part" "$base_url/$name"
    local actual
    actual="$(sha256sum "$target.part" | awk '{print $1}')"
    if [[ "$actual" != "$expected" ]]; then
        rm -f "$target.part"
        printf 'SHA-256 mismatch for %s: expected %s, got %s\n' "$name" "$expected" "$actual" >&2
        return 1
    fi
    mv "$target.part" "$target"
    printf 'OK %s\n' "$name"
}

cp "$manifest" "$destination/SHA256SUMS.txt"

zip_name=""
while IFS=$'\t' read -r name expected; do
    [[ -n "${name:-}" ]] || continue
    [[ -n "${expected:-}" ]] || { printf 'Malformed manifest line for %s\n' "$name" >&2; exit 1; }
    fetch_verified "$name" "$expected"
    if [[ "$name" == *.zip ]]; then
        zip_name="$name"
    fi
done < "$manifest"

[[ -n "$zip_name" ]] || { printf 'No zip maker kit found in %s\n' "$manifest" >&2; exit 1; }
release_dir="$destination/release"
rm -rf "$release_dir"
mkdir -p "$release_dir"
unzip -q "$destination/$zip_name" -d "$release_dir"
printf 'Pinned release %s verified and extracted to %s\n' "$version" "$release_dir"
