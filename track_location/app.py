#!/usr/bin/env python3
"""
iPhone Location Tracker with Alarm API

Writes one iPhone's Find My location to MongoDB at a fixed interval and
offers a small HTTP API (health, latest location, status, alarm).

The iCloud sign-in is not part of this process. Run login.py once (and again
when the session expires); this process waits for it and never signs in with
the password in a loop, because every such attempt sends a two-factor prompt
to the account's devices.
"""

import os
import threading
import time
from datetime import datetime, timezone
from functools import wraps

from dotenv import load_dotenv
from flask import Flask, jsonify, request
from pyicloud.exceptions import PyiCloudFailedLoginException
from pymongo import MongoClient

from icloud_session import (
    load_credentials,
    login_marker_time,
    needs_two_factor,
    open_service,
)

load_dotenv()

app = Flask(__name__)

API_KEY = os.getenv("API_KEY")
TRACKING_INTERVAL = int(os.getenv("TRACKING_INTERVAL", 300))
# How often to look for a new sign-in while waiting for one.
LOGIN_POLL_SECONDS = 30
# Which device to follow: its Find My model name, e.g. "iPhone 16 Pro". When
# empty or not found, the first iPhone on the account is used.
TARGET_DEVICE_MODEL = os.getenv("TARGET_DEVICE_MODEL", "iPhone 16 Pro")
# Consecutive failed reads before the session is treated as expired.
MAX_CONSECUTIVE_ERRORS = 3

mongo_collection = None
target_device = None

# What the health endpoint reports. `state` is one of:
#   starting     not connected to anything yet
#   needs_login  no usable iCloud session; run login.py
#   tracking     reading and storing locations
state = {
    "state": "starting",
    "detail": None,
    "device": None,
    "last_success": None,
    "last_error": None,
}
state_lock = threading.Lock()


def set_state(**changes):
    with state_lock:
        state.update(changes)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def require_api_key(f):
    """Reject requests that do not carry the configured API key."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not API_KEY:
            return jsonify({"error": "API_KEY not configured"}), 500

        provided_key = request.headers.get("X-API-Key") or request.args.get("api_key")
        if not provided_key:
            return jsonify({"error": "Missing API key"}), 401
        if provided_key != API_KEY:
            return jsonify({"error": "Invalid API key"}), 403
        return f(*args, **kwargs)

    return decorated_function


def require_device(f):
    """Answer 503 while there is no signed-in session to act on."""

    @wraps(f)
    def decorated_function(*args, **kwargs):
        if target_device is None:
            return jsonify({"error": "Not signed in to iCloud", "state": state["state"]}), 503
        return f(*args, **kwargs)

    return decorated_function


def connect_to_mongodb():
    mongodb_uri = os.getenv("MONGODB_URI")
    if not mongodb_uri:
        raise ValueError("MONGODB_URI is not set")

    client = MongoClient(mongodb_uri)
    client.admin.command("ping")
    print("Connected to MongoDB", flush=True)
    return client["findmy"]["device_locations"]


def find_target_device(api):
    devices = list(api.devices)
    for device in devices:
        if TARGET_DEVICE_MODEL and device.data.get("deviceDisplayName") == TARGET_DEVICE_MODEL:
            return device
    for device in devices:
        if device.data.get("deviceClass") == "iPhone":
            return device
    names = ", ".join(str(d.data.get("deviceDisplayName")) for d in devices) or "none"
    raise RuntimeError(f"No iPhone on this account (devices: {names})")


def try_connect() -> str:
    """Open the stored iCloud session once.

    Returns "ok" when tracking can start, "needs_login" when only a new
    sign-in can help, and "retry" for failures that may pass by themselves
    (no network, Apple unavailable).
    """
    global target_device

    credentials = load_credentials()
    if credentials is None:
        set_state(state="needs_login", detail="No sign-in yet. Run login.py.")
        return "needs_login"

    try:
        api = open_service(
            credentials["email"],
            credentials["password"],
            credentials.get("china_mainland", False),
        )
        if needs_two_factor(api):
            set_state(
                state="needs_login",
                detail="The iCloud session has expired. Run login.py.",
            )
            return "needs_login"
        device = find_target_device(api)
    except PyiCloudFailedLoginException as exc:
        # Apple refused the credentials (for example a changed password).
        set_state(state="needs_login", detail=f"Apple refused the sign-in: {exc}", last_error=now_iso())
        return "needs_login"
    except Exception as exc:
        set_state(state="starting", detail=f"Could not reach iCloud: {exc}", last_error=now_iso())
        print(f"Could not reach iCloud: {exc}", flush=True)
        return "retry"

    target_device = device
    name = device.data.get("name")
    set_state(state="tracking", detail=None, device=name)
    print(f"Tracking {name} ({device.data.get('deviceDisplayName')})", flush=True)
    return "ok"


def record_location():
    """Read the device once and store one document."""
    data = target_device.data
    status = target_device.status()

    try:
        location = target_device.location
    except Exception:
        location = None

    document = {
        "device_id": data.get("id"),
        "name": data.get("name", "Unknown"),
        "model": data.get("deviceDisplayName", "Unknown"),
        "device_class": data.get("deviceClass", "Unknown"),
        "battery_level": status.get("batteryLevel"),
        "battery_status": status.get("batteryStatus"),
    }

    if location:
        document["location"] = {
            "type": "Point",
            "coordinates": [location.get("longitude"), location.get("latitude")],
        }
        document["location_data"] = {
            "latitude": location.get("latitude"),
            "longitude": location.get("longitude"),
            "accuracy": location.get("horizontalAccuracy"),
            "position_type": location.get("positionType"),
            "is_old": location.get("isOld", False),
            "location_timestamp": location.get("timeStamp"),
        }
    else:
        document["location"] = None
        document["location_data"] = None

    result = mongo_collection.insert_one(document)
    # The timestamp comes from the database clock, not this machine's.
    mongo_collection.update_one(
        {"_id": result.inserted_id}, {"$currentDate": {"timestamp": True}}
    )
    return location is not None


def tracking_loop():
    """Wait for a sign-in, track until it stops working, then wait again."""
    global target_device

    while True:
        # One attempt per sign-in: once Apple asks for two-factor, retrying
        # with the password would send another prompt to the phone each time.
        # Only failures to reach Apple at all are retried.
        seen_marker = login_marker_time()
        outcome = try_connect()
        if outcome == "retry":
            time.sleep(TRACKING_INTERVAL)
            continue
        if outcome == "needs_login":
            print(f"Waiting for a sign-in: {state['detail']}", flush=True)
            while login_marker_time() == seen_marker:
                time.sleep(LOGIN_POLL_SECONDS)
            print("New sign-in found.", flush=True)
            continue

        errors = 0
        while errors < MAX_CONSECUTIVE_ERRORS:
            try:
                has_location = record_location()
                errors = 0
                set_state(last_success=now_iso())
                print(
                    "Stored a location" if has_location else "Stored a record without a location",
                    flush=True,
                )
            except Exception as exc:
                errors += 1
                set_state(last_error=now_iso())
                print(f"Read failed ({errors}/{MAX_CONSECUTIVE_ERRORS}): {exc}", flush=True)
            time.sleep(TRACKING_INTERVAL)

        # Several failures in a row usually mean the session expired. Drop it;
        # the outer loop makes one fresh attempt and then waits for login.py.
        target_device = None
        set_state(state="starting", detail="Reconnecting after repeated errors.")


@app.route("/")
def index():
    """Health check. No authentication; carries no location data."""
    with state_lock:
        return jsonify({"service": "iPhone Location Tracker", **state})


@app.route("/location", methods=["GET"])
@require_api_key
@require_device
def get_location():
    latest = mongo_collection.find_one(
        {"device_id": target_device.data.get("id")}, sort=[("timestamp", -1)]
    )
    if not latest:
        return jsonify({"error": "No location data found"}), 404

    latest["_id"] = str(latest["_id"])
    latest["timestamp"] = latest["timestamp"].isoformat()
    return jsonify(latest)


@app.route("/alarm", methods=["POST"])
@require_api_key
@require_device
def trigger_alarm():
    try:
        target_device.play_sound()
        return jsonify(
            {
                "status": "success",
                "message": f"Alarm triggered on {target_device.data.get('name')}",
                "timestamp": now_iso(),
            }
        )
    except Exception as exc:
        return jsonify({"status": "error", "message": str(exc)}), 500


@app.route("/status", methods=["GET"])
@require_api_key
@require_device
def get_status():
    try:
        status = target_device.status()
        data = target_device.data
        return jsonify(
            {
                "device_id": data.get("id"),
                "name": data.get("name"),
                "model": data.get("deviceDisplayName"),
                "battery_level": status.get("batteryLevel"),
                "battery_status": status.get("batteryStatus"),
                "device_status": data.get("deviceStatus"),
                "location_enabled": data.get("locationEnabled"),
                "timestamp": now_iso(),
            }
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


if __name__ == "__main__":
    mongo_collection = connect_to_mongodb()
    threading.Thread(target=tracking_loop, daemon=True).start()

    port = int(os.getenv("PORT", 5000))
    host = os.getenv("HOST", "0.0.0.0")
    print(f"Listening on {host}:{port}", flush=True)
    app.run(host=host, port=port, debug=False)
