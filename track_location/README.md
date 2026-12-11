# iPhone Location Tracker API

A small Flask service that writes one iPhone's Find My location to MongoDB
(`findmy.device_locations`) every few minutes, and can ring the phone.

## Run it on a server (Docker)

```bash
# from the repository root
export MONGODB_URI='mongodb+srv://...'
export API_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"   # optional, for /location /status /alarm
docker compose up -d --build
```

The container starts in the state `needs_login`. Sign in once, interactively:

```bash
docker compose exec tracker python login.py
```

It asks for the Apple ID, the password and the two-factor code. The tracker
notices the new sign-in within a minute; no restart is needed.

### Where the sign-in is kept

In the `findmy-data` volume (`/data` in the container): the Apple ID and
password in `credentials.json` (mode 0600) and pyicloud's session cookies in
`session/`. Nothing secret is in the image or in environment variables.

### When it stops

Apple expires a trusted session after roughly two months. The tracker then
reports `needs_login` on its health endpoint and waits. It does not retry with
the password, because each attempt would send a two-factor prompt to your
devices. Run `login.py` again.

```bash
curl -s http://127.0.0.1:5056/
# {"state": "tracking", "device": "...", "last_success": "...", ...}
```

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `MONGODB_URI` | (required) | MongoDB connection string |
| `API_KEY` | empty | Required by `/location`, `/status`, `/alarm` (header `X-API-Key`); without it they answer 500 |
| `TRACKING_INTERVAL` | `300` | Seconds between readings |
| `TARGET_DEVICE_MODEL` | `iPhone 16 Pro` | Find My model name to follow; falls back to the first iPhone on the account |
| `HOST_BIND` | `127.0.0.1` | Host address the API is published on |
| `HOST_PORT` | `5056` | Host port |

## Run it without Docker

```bash
pip install -r track_location/requirements.txt
export FINDMY_DATA_DIR=./data MONGODB_URI='mongodb+srv://...'
python track_location/login.py
python track_location/app.py
```

## Endpoints

| Method | Path | Auth | Returns |
|---|---|---|---|
| GET | `/` | none | Health: `state` (`starting`, `needs_login`, `tracking`), device name, last success and error times. No location data. |
| GET | `/location` | API key | Latest stored location |
| GET | `/status` | API key | Battery and device status |
| POST | `/alarm` | API key | Plays the Find My sound on the phone |
