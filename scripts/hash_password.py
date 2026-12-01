#!/usr/bin/env python3
"""Create a PBKDF2-SHA256 hash for the GrabFlow Render login."""

import getpass
import hashlib
import secrets

ITERATIONS = 600_000

password = getpass.getpass("GrabFlow login password (12+ characters): ")
confirmation = getpass.getpass("Confirm password: ")
if password != confirmation:
    raise SystemExit("Passwords do not match.")
if len(password) < 12:
    raise SystemExit("Use a password with at least 12 characters.")

salt = secrets.token_bytes(16)
digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
print(f"pbkdf2_sha256${ITERATIONS}${salt.hex()}${digest.hex()}")
