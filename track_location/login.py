#!/usr/bin/env python3
"""Sign the tracker in to iCloud. Run it interactively, inside the container:

    docker exec -it <container> python login.py

It asks for the Apple ID, the password and the two-factor code, stores the
trusted session in the data volume, and tells the running tracker to pick it
up. Apple expires a trusted session after roughly two months; when the
tracker's health endpoint reports "needs_login", run this again.
"""

import getpass
import sys

from icloud_session import (
    load_credentials,
    needs_two_factor,
    open_service,
    save_credentials,
    touch_login_marker,
)


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{prompt}{suffix}: ").strip()
    return value or default


def complete_two_factor(api) -> bool:
    if api.requires_2sa and not api.requires_2fa:
        print("This account uses legacy two-step verification, which is not supported.")
        return False

    # The sign-in itself already asked Apple to deliver a code.
    method = getattr(api, "two_factor_delivery_method", "unknown")
    notice = getattr(api, "two_factor_delivery_notice", None)
    if notice:
        print(notice)
    elif method == "sms":
        print("Apple sent a code by SMS.")
    else:
        print("Apple sent a prompt to your trusted devices. Allow it, then read the code.")

    for attempt in range(3):
        code = input("Two-factor code: ").strip().replace(" ", "")
        if api.validate_2fa_code(code):
            break
        print(f"That code was not accepted ({2 - attempt} attempt(s) left).")
    else:
        return False

    if not api.is_trusted_session and not api.trust_session():
        print("Signed in, but Apple did not mark the session as trusted.")
        print("Tracking will work now; the next sign-in may come sooner than usual.")
    return True


def main() -> int:
    saved = load_credentials() or {}

    print("iCloud sign-in for the location tracker")
    print("---------------------------------------")
    email = ask("Apple ID e-mail", saved.get("email", ""))
    password = getpass.getpass("Password (not shown): ")
    if not password and saved.get("password"):
        password = saved["password"]
        print("Using the saved password.")
    china_default = "y" if saved.get("china_mainland") else "n"
    china_mainland = ask("China mainland Apple ID? (y/n)", china_default).lower().startswith("y")

    if not email or not password:
        print("An e-mail and a password are required.")
        return 1

    print("\nSigning in...")
    try:
        api = open_service(email, password, china_mainland)
    except Exception as exc:  # pyicloud raises several unrelated types here
        print(f"Sign-in failed: {exc}")
        return 1

    if needs_two_factor(api) and not complete_two_factor(api):
        print("Two-factor verification failed. Nothing was saved.")
        return 1

    try:
        devices = list(api.devices)
    except Exception as exc:
        print(f"Signed in, but Find My did not answer: {exc}")
        return 1

    save_credentials(email, password, china_mainland)
    touch_login_marker()

    print("\nSigned in. Devices on this account:")
    for device in devices:
        data = device.data
        print(f"  - {data.get('name')} ({data.get('deviceDisplayName')})")
    print("\nThe tracker picks this up within a minute; no restart is needed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
