"""Generate the legacy bootstrap index or a signed ZIP update index."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.launcher_upgrade import sign_index, verify_index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--channel", choices=("legacy", "stable", "test"), required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--url", required=True, help="HTTPS URL of the published artifact")
    parser.add_argument("--mirror", action="append", default=[])
    parser.add_argument("--changelog", default="")
    parser.add_argument("--changelog-en", default="", help="Optional English release notes for the signed manifest")
    parser.add_argument("--signing-key", type=Path, help="Path to the hex-encoded Ed25519 private seed")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    legacy = args.channel == "legacy"
    expected_suffix = ".exe" if legacy else ".zip"
    if args.artifact.suffix.lower() != expected_suffix:
        parser.error(f"This channel requires a {expected_suffix} artifact")
    if not re.fullmatch(r"v\d+\.\d+\.\d+(?:-[a-zA-Z0-9.-]+)?", args.version):
        parser.error("Expected vMAJOR.MINOR.PATCH or a prerelease version")
    try:
        for url in [args.url, *args.mirror]:
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
                raise ValueError("All artifact URLs must be HTTPS")
        with args.artifact.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        manifest = {
            "latest_version": args.version,
            "download_url": args.url,
            "backup_urls": args.mirror,
            "file_size": args.artifact.stat().st_size,
            "sha256": digest,
            "changelog": args.changelog,
        }
        if legacy:
            index = manifest
        else:
            if args.changelog_en:
                manifest["changelog_en"] = args.changelog_en
            if args.signing_key is None:
                raise ValueError("--signing-key is required for the ZIP update index")
            key = Ed25519PrivateKey.from_private_bytes(
                bytes.fromhex(args.signing_key.read_text(encoding="ascii").strip())
            )
            manifest["channel"] = args.channel
            index = sign_index(manifest, key)
            verify_index(index, key.public_key().public_bytes_raw().hex(), args.channel)
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(index, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
