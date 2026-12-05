#!/usr/bin/env python3
"""Issue a Pare licence key.

    python tools/issue_license.py --customer "Acme Inc" --plan team --days 365
    python tools/issue_license.py --customer "Acme Inc" --plan trial --days 14

Reads the Ed25519 signing key (64 hex chars) from $PARE_SIGNING_KEY or the file
named by --key-file. Keep that key out of the repository: anyone who has it can
mint licences. Run with --new-keypair once to create one; put the public half
in pare/pro/license.py.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pare.pro import ed25519  # noqa: E402
from pare.pro.license import PLANS, issue, parse  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--customer")
    ap.add_argument("--plan", choices=sorted(PLANS), default="team")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--repos", type=int, help="repository cap written into the key")
    ap.add_argument("--sub", help="Paddle subscription ID (sub_...): the key then renews itself while it is active")
    ap.add_argument("--key-file", default=".secrets/pare-signing-key")
    ap.add_argument("--new-keypair", action="store_true", help="create a signing key at --key-file and print its public half")
    args = ap.parse_args()

    key_path = Path(args.key_file)
    if args.new_keypair:
        if key_path.exists():
            print(f"{key_path} already exists; refusing to overwrite it.", file=sys.stderr)
            return 1
        key_path.parent.mkdir(parents=True, exist_ok=True)
        secret = secrets.token_bytes(32)
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, secret.hex().encode() + b"\n")
        os.close(fd)
        print(f"Signing key written to {key_path} (keep it secret).")
        print(f"Public key: {ed25519.public_key(secret).hex()}")
        return 0

    raw = os.environ.get("PARE_SIGNING_KEY") or (key_path.read_text() if key_path.exists() else "")
    if not raw.strip():
        print("No signing key. Set PARE_SIGNING_KEY or pass --key-file.", file=sys.stderr)
        return 1
    if not args.customer:
        ap.error("--customer is required")
    secret = bytes.fromhex(raw.strip())
    expires = time.strftime("%Y-%m-%d", time.gmtime(time.time() + args.days * 86400))
    key = issue(secret, customer=args.customer, plan=args.plan, expires=expires,
                key_id=secrets.token_hex(6), repos=args.repos, sub=args.sub)
    lic = parse(key, ed25519.public_key(secret))
    print(key)
    print(f"# {lic.describe()}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
