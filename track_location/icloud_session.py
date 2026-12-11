"""Where the iCloud sign-in lives on disk, shared by the tracker and login.py.

Everything is kept in one data directory (a Docker volume on a server):

    credentials.json   Apple ID e-mail and password, mode 0600
    session/           pyicloud's cookies and session token
    login-marker       touched by login.py after each successful sign-in

Nothing here is ever baked into an image or passed through environment
variables, so the Apple ID password stays on the machine that runs the tracker.
"""

import json
import os
from pathlib import Path

from pyicloud import PyiCloudService

DATA_DIR = Path(os.getenv("FINDMY_DATA_DIR", "/data"))
CREDENTIALS_FILE = DATA_DIR / "credentials.json"
SESSION_DIR = DATA_DIR / "session"
LOGIN_MARKER = DATA_DIR / "login-marker"


def load_credentials() -> dict | None:
    """Return the saved credentials, or None if nobody has signed in yet."""
    if not CREDENTIALS_FILE.exists():
        return None
    return json.loads(CREDENTIALS_FILE.read_text())


def save_credentials(email: str, password: str, china_mainland: bool) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Create with 0600 from the start rather than chmod-ing afterwards.
    fd = os.open(CREDENTIALS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(
            {"email": email, "password": password, "china_mainland": china_mainland}, f
        )
    os.chmod(CREDENTIALS_FILE, 0o600)


def login_marker_time() -> float:
    """Modification time of the marker, or 0 if login.py has never completed."""
    try:
        return LOGIN_MARKER.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def touch_login_marker() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOGIN_MARKER.touch()


def open_service(email: str, password: str, china_mainland: bool) -> PyiCloudService:
    """Open an iCloud session that stores its cookies in the data directory.

    If the stored session is no longer trusted, this signs in with the password,
    and Apple then sends a two-factor prompt to the account's devices. Callers
    must therefore not call this in a retry loop.
    """
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(SESSION_DIR, 0o700)
    return PyiCloudService(
        email,
        password,
        cookie_directory=str(SESSION_DIR),
        china_mainland=china_mainland,
    )


def needs_two_factor(api: PyiCloudService) -> bool:
    return bool(api.requires_2fa or api.requires_2sa)
