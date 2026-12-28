"""Generate ADMIN_PASSWORD_HASH and ADMIN_TOTP_SECRET for .env."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

import pyotp

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.admin_auth_service import hash_password


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate ArogyaMitra Admin Password Hash + TOTP Secret")
    parser.add_argument("--password", type=str, default=None, help="Admin password (if omitted, prompts securely)")
    parser.add_argument("--issuer", type=str, default="ArogyaMitra Admin", help="Authenticator app issuer name")
    parser.add_argument("--account", type=str, default="admin@arogyamitra.local", help="Authenticator account label")
    args = parser.parse_args()

    password = args.password
    if not password:
        password = getpass.getpass("Enter new admin password: ")
        confirm = getpass.getpass("Confirm admin password: ")
        if password != confirm:
            print("Error: Passwords do not match.", file=sys.stderr)
            sys.exit(1)
    if len(password) < 8:
        print("Error: Password must be at least 8 characters.", file=sys.stderr)
        sys.exit(1)

    pw_hash = hash_password(password)
    totp_secret = pyotp.random_base32()
    uri = pyotp.TOTP(totp_secret).provisioning_uri(name=args.account, issuer_name=args.issuer)

    print("\n--- Add these lines to fastapi_backend/.env ---")
    print(f"ADMIN_PASSWORD_HASH={pw_hash}")
    print(f"ADMIN_TOTP_SECRET={totp_secret}")
    print("ADMIN_SESSION_TTL_SECONDS=900")
    print("\n--- Scan / Import into Google Authenticator or Authy ---")
    print(f"otpauth URI: {uri}\n")


if __name__ == "__main__":
    main()
