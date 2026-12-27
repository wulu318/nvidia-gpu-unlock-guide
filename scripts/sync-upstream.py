#!/usr/bin/env python3
"""Sync the guide to the latest stable release of nv-uefi-unlocker."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RELEASES = ROOT / "releases"
CURRENT_JSON = RELEASES / "current.json"
CURRENT_MANIFEST = RELEASES / "current-manifest.txt"
UPSTREAM = "physicsdolphin/nv-uefi-unlocker"
API_ROOT = f"https://api.github.com/repos/{UPSTREAM}"


def api_get(url: str) -> Any:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "nvidia-gpu-unlock-guide-sync",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API {error.code} for {url}: {body}") from error


def version_tuple(tag: str) -> tuple[int, ...]:
    parts = [int(value) for value in re.findall(r"\d+", tag)[:3]]
    if len(parts) < 3:
        raise RuntimeError(f"Unsupported release tag: {tag!r}")
    return tuple(parts)


def natural_key(value: str) -> list[Any]:
    return [int(token) if token.isdigit() else token.lower() for token in re.split(r"(\d+)", value)]


def digest_of(asset: dict[str, Any]) -> str:
    digest = str(asset.get("digest") or "")
    if not digest.startswith("sha256:"):
        raise RuntimeError(f"Release asset has no SHA-256 digest: {asset.get('name')}")
    value = digest.split(":", 1)[1].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise RuntimeError(f"Invalid SHA-256 digest for {asset.get('name')}")
    return value


def pick_asset(
    assets: list[dict[str, Any]],
    predicate: Any,
    *,
    label: str,
    required: bool = True,
) -> dict[str, Any] | None:
    matches = [asset for asset in assets if predicate(str(asset.get("name") or ""))]
    if not matches:
        if required:
            raise RuntimeError(f"Required upstream asset not found: {label}")
        return None
    return max(matches, key=lambda asset: natural_key(str(asset["name"])))


def select_assets(release_assets: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    selected: list[tuple[str, dict[str, Any], bool, str]] = []

    maker = pick_asset(
        release_assets,
        lambda name: name.startswith("nv-uefi-unlocker-") and name.endswith(".zip"),
        label="maker zip",
    )
    ssdiag = pick_asset(
        release_assets,
        lambda name: name.startswith("ssdiag-x86_64-windows-") and name.endswith(".exe"),
        label="Windows ssdiag",
    )
    assert maker is not None and ssdiag is not None
    selected.extend(
        [
            (maker["name"], maker, True, "Official maker kit"),
            (
                ssdiag["name"],
                ssdiag,
                True,
                "Windows in-OS read-back diagnostic; intentionally not inside the maker zip",
            ),
        ]
    )

    optional_groups = [
        (
            "standalone transaction EFI",
            lambda name: name.startswith("BOOTX64.EFI.")
            and "readonly" not in name.lower(),
            "Standalone transaction EFI",
        ),
        (
            "read-only EFI",
            lambda name: name.startswith("BOOTX64.EFI.readonly."),
            "Read-only negative-control EFI",
        ),
        (
            "Windows falcgen",
            lambda name: name.startswith("falcgen-x86_64-windows-") and name.endswith(".exe"),
            "Windows payload generator",
        ),
        (
            "Linux falcgen",
            lambda name: name.startswith("falcgen-x86_64-linux-")
            and not name.endswith(".exe"),
            "Linux payload generator",
        ),
        (
            "Secure Boot Windows helper",
            lambda name: name == "make-secureboot-cert.ps1",
            "Secure Boot Route B certificate helper for Windows",
        ),
        (
            "Secure Boot Bash helper",
            lambda name: name == "make-secureboot-cert.sh",
            "Secure Boot Route B certificate helper for Bash",
        ),
    ]
    for label, predicate, purpose in optional_groups:
        asset = pick_asset(release_assets, predicate, label=label, required=False)
        if asset is not None:
            selected.append((asset["name"], asset, False, purpose))

    result: dict[str, dict[str, Any]] = {}
    for name, asset, required, purpose in selected:
        result[name] = {
            "sha256": digest_of(asset),
            "required": required,
            "purpose": purpose,
        }
    return result


def manifest_text(assets: dict[str, dict[str, Any]]) -> str:
    return "".join(f"{entry['sha256']}  {name}\n" for name, entry in assets.items())


def write_current(lock: dict[str, Any]) -> None:
    CURRENT_JSON.write_text(
        json.dumps(lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    CURRENT_MANIFEST.write_text(manifest_text(lock["assets"]), encoding="ascii", newline="\n")


def validate_current() -> None:
    if not CURRENT_JSON.exists() or not CURRENT_MANIFEST.exists():
        raise RuntimeError("Missing releases/current.json or current-manifest.txt")
    lock = json.loads(CURRENT_JSON.read_text(encoding="utf-8"))
    assets = lock.get("assets")
    if not isinstance(assets, dict) or len(assets) < 2:
        raise RuntimeError("current.json has too few assets")
    required_names = [name for name, entry in assets.items() if entry.get("required")]
    if not any(name.endswith(".zip") for name in required_names):
        raise RuntimeError("current.json has no required maker zip")
    if not any(name.startswith("ssdiag-") for name in required_names):
        raise RuntimeError("current.json has no required ssdiag")
    expected = manifest_text(assets)
    actual = CURRENT_MANIFEST.read_text(encoding="ascii")
    if actual != expected:
        raise RuntimeError("current-manifest.txt does not match current.json")
    for name, entry in assets.items():
        if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", ""))):
            raise RuntimeError(f"Invalid digest in current.json for {name}")


def refresh_docs(old: dict[str, Any], new: dict[str, Any], notes_path: Path) -> None:
    today = str(new["snapshot_date"])
    old_tag = str(old["recommended_stable"]["tag"])
    new_tag = str(new["recommended_stable"]["tag"])
    old_version = old_tag.lstrip("v")
    new_version = new_tag.lstrip("v")
    old_commit = str(old["recommended_stable"]["commit"])
    new_commit = str(new["recommended_stable"]["commit"])

    old_assets = old["assets"]
    new_assets = new["assets"]
    old_names = list(old_assets)
    new_names = list(new_assets)

    def find_name(names: list[str], test: Any) -> str | None:
        return next((name for name in names if test(name)), None)

    old_zip = find_name(old_names, lambda name: name.endswith(".zip"))
    new_zip = find_name(new_names, lambda name: name.endswith(".zip"))
    old_ssdiag = find_name(old_names, lambda name: name.startswith("ssdiag-"))
    new_ssdiag = find_name(new_names, lambda name: name.startswith("ssdiag-"))

    replacements: list[tuple[str, str]] = [(old_commit, new_commit)]
    if old_zip and new_zip:
        replacements.append((old_zip, new_zip))
        replacements.append(
            (
                str(old_assets[old_zip]["sha256"]),
                str(new_assets[new_zip]["sha256"]),
            )
        )
    if old_ssdiag and new_ssdiag:
        replacements.append((old_ssdiag, new_ssdiag))
        replacements.append(
            (
                str(old_assets[old_ssdiag]["sha256"]),
                str(new_assets[new_ssdiag]["sha256"]),
            )
        )

    common_old = [name for name in old_names if name in new_assets]
    for name in common_old:
        old_hash = str(old_assets[name]["sha256"])
        new_hash = str(new_assets[name]["sha256"])
        if old_hash != new_hash:
            replacements.append((old_hash, new_hash))

    if old_version != new_version:
        replacements.append((old_version, new_version))

    docs = [ROOT / "README.md", ROOT / "AGENTS.md", *sorted((ROOT / "docs").glob("*.md"))]
    for path in docs:
        text = path.read_text(encoding="utf-8")
        original = text
        for source, target in replacements:
            if source:
                text = text.replace(source, target)
        text = re.sub(r"(资料快照：|核查日期：)\d{4}-\d{2}-\d{2}", rf"\g<1>{today}", text)
        if text != original:
            path.write_text(text, encoding="utf-8", newline="\n")

    notes_path.parent.mkdir(parents=True, exist_ok=True)
    notes_path.write_text(
        f"# Upstream release {new_tag}\n\n"
        f"- Repository: https://github.com/{UPSTREAM}\n"
        f"- Release: {new['recommended_stable']['release_url']}\n"
        f"- Commit: `{new_commit}`\n"
        f"- Published: {new['recommended_stable']['published_at']}\n\n"
        "> Archived automatically from the GitHub Release body. Review the generated "
        "guide diff before relying on changed behavior.\n\n"
        f"{new.get('_release_body', '').strip()}\n",
        encoding="utf-8",
        newline="\n",
    )


def make_lock(release: dict[str, Any], commit: dict[str, Any], main: dict[str, Any]) -> dict[str, Any]:
    tag = str(release["tag_name"])
    today = datetime.now(timezone.utc).date().isoformat()
    assets = select_assets(list(release.get("assets") or []))
    return {
        "schema": 1,
        "snapshot_date": today,
        "upstream": {
            "repository": UPSTREAM,
            "url": f"https://github.com/{UPSTREAM}",
            "license": "GPL-2.0-only",
        },
        "recommended_stable": {
            "tag": tag,
            "commit": str(commit["sha"]),
            "published_at": release.get("published_at") or release.get("created_at"),
            "release_url": release.get("html_url"),
            "scope": "Stable pre-driver Tensor-rate unlock for RTX 20/30/40; no experimental TPC or ReBAR path",
        },
        "main_snapshot": {
            "commit": str(main["sha"]),
            "committed_at": main["commit"]["committer"]["date"],
            "use_for_deployment": False,
            "reason": "Contains experimental/pre-release TPC and ReBAR work beyond the stable guide",
        },
        "manifest": {
            "file": "current-manifest.txt",
            "source": "github-release-asset-digests",
        },
        "assets": assets,
        "policy": {
            "proprietary_nvidia_firmware_bundled": False,
            "allow_hash_bypass": False,
            "allow_auto_follow_main": False,
            "allow_experimental_tpc_or_rebar_in_default_path": False,
            "follow_upstream_channel": "latest-stable-release",
        },
        "_release_body": str(release.get("body") or ""),
    }


def set_output(changed: bool, tag: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        return
    with open(output, "a", encoding="utf-8") as handle:
        handle.write(f"changed={'true' if changed else 'false'}\n")
        handle.write(f"tag={tag}\n")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="validate current files without network")
    args = parser.parse_args()

    validate_current()
    if args.check:
        print("Current release files are internally consistent.")
        return 0

    current = json.loads(CURRENT_JSON.read_text(encoding="utf-8"))
    current_tag = str(current["recommended_stable"]["tag"])
    release = api_get(f"{API_ROOT}/releases/latest")
    latest_tag = str(release.get("tag_name") or "")
    if release.get("draft") or release.get("prerelease"):
        raise RuntimeError(f"Latest release endpoint returned non-stable tag {latest_tag}")
    if version_tuple(latest_tag) < version_tuple(current_tag):
        print(f"Upstream latest {latest_tag} is older than pinned {current_tag}; no change.")
        set_output(False, current_tag)
        return 0
    if latest_tag == current_tag:
        print(f"Already pinned to latest stable release {current_tag}.")
        set_output(False, current_tag)
        return 0

    commit = api_get(f"{API_ROOT}/commits/{latest_tag}")
    main_commit = api_get(f"{API_ROOT}/commits/main")
    new_lock = make_lock(release, commit, main_commit)
    release_body = str(new_lock.pop("_release_body", ""))
    archive = RELEASES / latest_tag
    archive.mkdir(parents=True, exist_ok=True)
    notes_path = archive / "UPSTREAM-RELEASE.md"
    refresh_docs(current, {**new_lock, "_release_body": release_body}, notes_path)
    (archive / "RELEASE.lock.json").write_text(
        json.dumps(new_lock, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (archive / "SHA256SUMS.txt").write_text(
        manifest_text(new_lock["assets"]),
        encoding="ascii",
        newline="\n",
    )
    write_current(new_lock)
    validate_current()
    print(f"Updated guide from {current_tag} to {latest_tag}.")
    set_output(True, latest_tag)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"sync-upstream failed: {error}", file=sys.stderr)
        raise SystemExit(1)
