# Mactus Automation Dashboard

A locally hosted Flask dashboard for 8-plate batches. CSV files are stored in `data/`.
The dashboard connects to Moonraker using only the Raspberry Pi IP address and API key.
The application constructs `http://<Pi-IP>:7125` internally; the user does not enter a URL.

## Important safety / integration notes

- The dashboard does **not** issue stepper movement commands.
- The exposure timer starts only after the Pi-side helper posts an upward rotation count of at least 11.
- Timer completion changes the plate to `EXPOSURE_COMPLETE_WAITING_CLOSE`.
- The Pi-side helper must confirm the lid-close action by posting `lid_closed`.
- Do not treat Klipper commanded position as proof of physical movement. If physical confirmation is required, use encoder/sensor feedback.
- The `/api/motor/event` endpoint is intended for a helper running on the same Raspberry Pi. Restrict access with firewall rules and set `MACTUS_MOTOR_TOKEN`.

## Install on Raspberry Pi

```bash
sudo apt update
sudo apt install -y python3 python3-venv
cd ~/mactus_automation_dashboard
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open `http://<RASPBERRY_PI_IP>:5000` from a computer on the same network.

## First login

- Username: `admin`
- Temporary password: `ChangeMe123!`

Change the password immediately from Settings after login.

## Moonraker connection

In Settings, enter:
- Raspberry Pi IP: e.g. `192.168.33.6`
- Moonraker API key

Port `7125` is fixed in the backend. The API key is saved in `data/connection.json`, which is kept on the Pi and is not returned to browser JavaScript. Protect this file and do not publish it.

## Motor-helper event contract

The future Raspberry Pi Python helper should POST JSON to:

`http://127.0.0.1:5000/api/motor/event`

Headers:
`Content-Type: application/json`
`X-Mactus-Motor-Token: <same token configured in MACTUS_MOTOR_TOKEN>`

Examples:

```json
{"event":"position_detected","plate_number":1}
{"event":"rotation_update","plate_number":1,"rotations":11,"direction":"up"}
{"event":"lid_closed","plate_number":1,"rotations":10,"direction":"down"}
{"event":"plate_detected","plate_number":2}
{"event":"rotation_update","plate_number":2,"rotations":11,"direction":"up"}
```

The `lid_closed` event is accepted only after the exposure timer has expired. The helper should send it only after it has independently confirmed the close movement.

For a helper token, create a long random value and set it before starting Flask:

```bash
export MACTUS_MOTOR_TOKEN='replace-with-a-long-random-secret'
```

For persistent deployment, put this variable in a protected service environment rather than typing it every time.

## Data files

- `data/batches.csv`: batch-level metadata
- `data/plates.csv`: one row per plate
- `data/events.csv`: audit trail
- `data/users.csv`: local login credentials (password hashes only)
- `data/connection.json`: Pi IP and Moonraker API key

Back up the `data/` directory regularly. CSV is convenient for a prototype, but it does not provide database transactions or strong concurrent-write protection across multiple app processes.
