from flask import Flask, jsonify, render_template, request, redirect, url_for, session, flash
from functools import wraps
from pathlib import Path
from datetime import datetime, timezone
import csv
import os
import secrets
import hashlib
import hmac
import ipaddress
import re
import threading

from moonraker_client import MoonrakerClient, MoonrakerError

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
DATA.mkdir(exist_ok=True)

CONFIG_FILE = DATA / "connection.json"
BATCHES_FILE = DATA / "batches.csv"
PLATES_FILE = DATA / "plates.csv"
EVENTS_FILE = DATA / "events.csv"
USERS_FILE = DATA / "users.csv"

app = Flask(__name__)
app.secret_key = os.environ.get("MACTUS_SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

lock = threading.RLock()
active_macro_batches = set()

PORT = 7125
MIN_PLATES = 1
MAX_PLATES = 8
PLATE_COUNT = MAX_PLATES
PASSWORD_ITERATIONS = 180000

moonraker = MoonrakerClient(CONFIG_FILE, port=PORT)

GCODE_BY_PLATE_COUNT = {
    4: "PLATES_FOUR_GCODE",
    8: "PLATES_EIGHT_GCODE",
}

UNIT_MULTIPLIERS = {
    "s": 1,
    "sec": 1,
    "secs": 1,
    "second": 1,
    "seconds": 1,
    "m": 60,
    "min": 60,
    "mins": 60,
    "minute": 60,
    "minutes": 60,
    "h": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
}

USER_FIELDS = ["username", "salt", "password_hash", "role"]

BATCH_FIELDS = [
    "batch_id", "batch_name", "created_at", "operator", "media_type",
    "exposure_seconds", "exposure_label", "notes", "total_plates",
    "status", "completed_at"
]

PLATE_FIELDS = [
    "plate_id", "batch_id", "plate_number", "sample_id", "status",
    "positioned_at", "timer_started_at", "timer_ends_at",
    "timer_completed_at", "lid_closed_at", "elapsed_seconds",
    "last_rotation_count", "last_direction"
]

EVENT_FIELDS = [
    "event_id", "timestamp", "batch_id", "plate_id", "plate_number",
    "event", "rotation_count", "direction", "details"
]


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_iso(ts):
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def format_elapsed(seconds):
    total = max(0, int(seconds))
    hours = total // 3600
    minutes = (total % 3600) // 60
    secs = total % 60
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def compute_batch_time_taken(batch):
    start_dt = parse_iso(batch.get("created_at", ""))
    if not start_dt:
        return "—"
    if batch.get("status") == "RUNNING":
        end_dt = datetime.now(timezone.utc)
    else:
        end_dt = parse_iso(batch.get("completed_at", "")) or datetime.now(timezone.utc)
    return format_elapsed((end_dt - start_dt).total_seconds())


def read_csv(path):
    if not path.exists():
        return []

    with path.open("r", newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def write_csv(path, fields, rows):
    temporary_file = path.with_suffix(".tmp")

    with temporary_file.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    os.replace(temporary_file, path)


def append_csv(path, fields, row):
    exists = path.exists()

    with path.open("a", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)

        if not exists:
            writer.writeheader()

        writer.writerow({key: row.get(key, "") for key in fields})


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode(),
        salt.encode(),
        PASSWORD_ITERATIONS
    ).hex()


def ensure_files():
    for path, fields in [
        (BATCHES_FILE, BATCH_FIELDS),
        (PLATES_FILE, PLATE_FIELDS),
        (EVENTS_FILE, EVENT_FIELDS)
    ]:
        if not path.exists():
            write_csv(path, fields, [])

    if not USERS_FILE.exists():
        salt = secrets.token_hex(16)

        admin = {
            "username": "admin",
            "salt": salt,
            "password_hash": hash_password("ChangeMe123!", salt),
            "role": "admin"
        }

        write_csv(USERS_FILE, USER_FIELDS, [admin])


ensure_files()


def parse_exposure_seconds(data):
    """Convert dashboard exposure inputs (sec, min, or hr) cleanly into integer seconds."""
    if data.get("exposure_value") is not None:
        raw_val = data.get("exposure_value")
        raw_unit = str(data.get("exposure_unit", "seconds")).strip().lower()
        try:
            numeric_val = float(raw_val)
        except (TypeError, ValueError):
            return 0, ""
        multiplier = UNIT_MULTIPLIERS.get(raw_unit, 1)
        seconds = int(round(numeric_val * multiplier))
        display_num = int(numeric_val) if numeric_val.is_integer() else numeric_val
        label = str(data.get("exposure_label", "")).strip() or f"{display_num} {raw_unit}"
        return seconds, label

    raw_seconds = data.get("exposure_seconds", 0)
    raw_unit = str(data.get("exposure_unit", "")).strip().lower()

    if isinstance(raw_seconds, str):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*", raw_seconds)
        if match:
            numeric_val = float(match.group(1))
            inline_unit = match.group(2).lower() or raw_unit or "seconds"
            multiplier = UNIT_MULTIPLIERS.get(inline_unit, 1)
            seconds = int(round(numeric_val * multiplier))
            display_num = int(numeric_val) if numeric_val.is_integer() else numeric_val
            label = str(data.get("exposure_label", "")).strip() or f"{display_num} {inline_unit}"
            return seconds, label
        return 0, ""

    try:
        numeric_val = float(raw_seconds)
    except (TypeError, ValueError):
        return 0, ""

    multiplier = UNIT_MULTIPLIERS.get(raw_unit, 1) if raw_unit else 1
    seconds = int(round(numeric_val * multiplier))
    label = str(data.get("exposure_label", "")).strip() or format_elapsed(seconds)
    return seconds, label


def get_gcode_script_name(plate_count):
    return GCODE_BY_PLATE_COUNT.get(
        int(plate_count),
        f"PLATES_{int(plate_count)}_GCODE"
    )


def build_macro_command(plate_count, exposure_seconds):
    macro_name = get_gcode_script_name(plate_count)
    exp_val = max(1, int(exposure_seconds))
    return f"{macro_name} EXPOSURE={exp_val}"


def complete_batch_from_hardware(batch_id, reason):
    with lock:
        batch = next((b for b in current_batch_rows() if b["batch_id"] == batch_id), None)
        if not batch or batch.get("status") != "RUNNING":
            return False
        done_ts = utc_now()
        for plate in current_plates():
            if plate["batch_id"] == batch_id and plate["status"] != "COMPLETED":
                update_plate(
                    batch_id,
                    plate["plate_number"],
                    status="COMPLETED",
                    timer_completed_at=done_ts,
                    lid_closed_at=done_ts
                )
        update_batch(batch_id, status="COMPLETED", completed_at=done_ts)
        add_event(
            batch,
            None,
            "batch_completed_hw_verified",
            details=reason
        )
        return True


def execute_macro_worker(batch_id, script, timeout=650000):
    """Run the full Klipper macro via Moonraker and mark complete only after the script finishes."""
    with lock:
        active_macro_batches.add(batch_id)

    try:
        with lock:
            start_batch = next((b for b in current_batch_rows() if b["batch_id"] == batch_id), None)
            if start_batch:
                add_event(
                    start_batch,
                    None,
                    "macro_started",
                    details=f"Executing full {script} sequence on hardware."
                )

        # Moonraker's /printer/gcode/script blocks until the queued macro & M400 moves complete
        moonraker.post_gcode(script, timeout=timeout)

        # Confirm Klipper is still connected and ready after the macro finishes
        hw = query_hardware_signals()
        if not hw.get("connected") or not hw.get("klipper_ready"):
            raise RuntimeError(f"Klipper not ready after {script}: {hw.get('message', 'unknown state')}")

        with lock:
            batch = next((b for b in current_batch_rows() if b["batch_id"] == batch_id), None)
            if batch and batch.get("status") == "RUNNING":
                complete_batch_from_hardware(
                    batch_id,
                    f"Completed full {script} execution on hardware."
                )

    except Exception as exc:
        err_detail = str(exc)[:200]

        with lock:
            batch = next((b for b in current_batch_rows() if b["batch_id"] == batch_id), None)
            if batch and batch.get("status") == "RUNNING":
                done_ts = utc_now()
                for plate in current_plates():
                    if plate["batch_id"] == batch_id and plate["status"] != "COMPLETED":
                        update_plate(
                            batch_id,
                            plate["plate_number"],
                            status="FAULT"
                        )
                update_batch(batch_id, status="STOPPED", completed_at=done_ts)
                add_event(
                    batch,
                    None,
                    "macro_execution_error",
                    details=f"Error running {script}: {err_detail}"
                )
    finally:
        with lock:
            active_macro_batches.discard(batch_id)


def query_hardware_signals():
    """Query Moonraker/Klipper hardware state."""
    try:
        info = moonraker.get_printer_info()
        klipper_state = str(info.get("klipper_state", "Unknown"))
        klipper_ready = bool(info.get("klipper_ready", False))

        status = moonraker.query_objects(["idle_timeout", "print_stats"], timeout=2.5)
        idle_state = str(status.get("idle_timeout", {}).get("state", "Unknown"))
        print_state = str(status.get("print_stats", {}).get("state", "Unknown"))

        hw_busy = (
            klipper_ready
            and (idle_state.lower() == "printing" or print_state.lower() in {"printing", "paused"})
        )

        return {
            "connected": True,
            "klipper_state": klipper_state,
            "klipper_ready": klipper_ready,
            "idle_state": idle_state,
            "print_state": print_state,
            "hw_busy": hw_busy,
            "message": info.get("message", "Moonraker connected")
        }
    except MoonrakerError as exc:
        return {
            "connected": False,
            "klipper_state": "Disconnected",
            "klipper_ready": False,
            "idle_state": "Unknown",
            "print_state": "Unknown",
            "hw_busy": False,
            "message": str(exc)[:180]
        }


def current_batch_rows():
    return read_csv(BATCHES_FILE)


def current_plates():
    plates = read_csv(PLATES_FILE)
    changed = False
    for plate in plates:
        if plate.get("status") == "WAITING_FOR_11_ROTATIONS":
            plate["status"] = "RUNNING"
            changed = True
    if changed:
        write_csv(PLATES_FILE, PLATE_FIELDS, plates)
    return plates


def active_batch():
    batches = current_batch_rows()

    active = [
        batch for batch in batches
        if batch.get("status") == "RUNNING"
    ]

    return active[-1] if active else None


def plate_for(batch_id, number):
    for plate in current_plates():
        if (
            plate["batch_id"] == batch_id
            and int(plate["plate_number"]) == int(number)
        ):
            return plate

    return None


def update_plate(batch_id, number, **updates):
    plates = current_plates()
    found = False

    for plate in plates:
        if (
            plate["batch_id"] == batch_id
            and int(plate["plate_number"]) == int(number)
        ):
            plate.update({
                key: str(value)
                for key, value in updates.items()
            })

            found = True
            break

    if found:
        write_csv(PLATES_FILE, PLATE_FIELDS, plates)

    return found


def update_batch(batch_id, **updates):
    batches = current_batch_rows()

    for batch in batches:
        if batch["batch_id"] == batch_id:
            batch.update({
                key: str(value)
                for key, value in updates.items()
            })

            write_csv(BATCHES_FILE, BATCH_FIELDS, batches)
            return True

    return False


def add_event(batch, plate, event_name, rotations="", direction="", details=""):
    append_csv(EVENTS_FILE, EVENT_FIELDS, {
        "event_id": secrets.token_hex(6),
        "timestamp": utc_now(),
        "batch_id": batch.get("batch_id", "") if batch else "",
        "plate_id": plate.get("plate_id", "") if plate else "",
        "plate_number": plate.get("plate_number", "") if plate else "",
        "event": event_name,
        "rotation_count": rotations,
        "direction": direction,
        "details": details
    })


def batch_summary():
    batch = active_batch()
    plates = current_plates()

    if batch:
        selected = [
            plate for plate in plates
            if plate["batch_id"] == batch["batch_id"]
        ]

        return {
            "batch": {**batch, "time_taken": compute_batch_time_taken(batch)},
            "plates": selected
        }

    return {
        "batch": None,
        "plates": []
    }


def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("username"):
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required."}), 401

            return redirect(url_for("login"))

        return fn(*args, **kwargs)

    return wrapped


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapped(*args, **kwargs):
        if session.get("role") != "admin":
            return jsonify({
                "error": "Administrator permission required."
            }), 403

        return fn(*args, **kwargs)

    return wrapped


# --------------------------------------------------
# LOGIN
# --------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        for user in read_csv(USERS_FILE):
            if hmac.compare_digest(user["username"], username):
                candidate = hash_password(password, user["salt"])

                if hmac.compare_digest(candidate, user["password_hash"]):
                    session.clear()
                    session["username"] = username
                    session["role"] = user.get("role", "operator")

                    return redirect(url_for("index"))

        flash("Invalid username or password.")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    return render_template(
        "index.html",
        username=session.get("username"),
        is_admin=session.get("role") == "admin"
    )


# --------------------------------------------------
# OVERVIEW AND MACHINE STATUS
# --------------------------------------------------

def get_machine_status(hw=None):
    signals = hw or query_hardware_signals()
    if signals.get("connected"):
        return {
            "connected": True,
            "state": signals.get("klipper_state", "Connected"),
            "idle_state": signals.get("idle_state", "Unknown"),
            "print_state": signals.get("print_state", "Unknown"),
            "hw_busy": signals.get("hw_busy", False),
            "message": signals.get("message", "Moonraker connected")
        }

    return {
        "connected": False,
        "state": "Disconnected",
        "idle_state": "Unknown",
        "print_state": "Unknown",
        "hw_busy": False,
        "message": signals.get("message", "Disconnected")
    }


@app.get("/api/overview")
@login_required
def api_overview():
    with lock:
        hw = query_hardware_signals()
        state = batch_summary()
        batches = current_batch_rows()
        plates = current_plates()

        completed_batches = sum(
            1 for batch in batches
            if batch["status"] == "COMPLETED"
        )

        completed_plates = sum(
            1 for plate in plates
            if plate["status"] == "COMPLETED"
        )

        overview_batches = [
            {
                "batch_id": batch.get("batch_id", ""),
                "batch_name": batch.get("batch_name", ""),
                "status": batch.get("status", ""),
                "time_taken": compute_batch_time_taken(batch)
            }
            for batch in reversed(batches)
        ]

        return jsonify({
            **state,
            "completed_batches": completed_batches,
            "completed_plates": completed_plates,
            "total_batches": len(batches),
            "overview_batches": overview_batches,
            "machine": get_machine_status(hw)
        })


@app.get("/api/machine")
@login_required
def api_machine():
    return jsonify(get_machine_status())


# --------------------------------------------------
# CONNECTION SETTINGS
# --------------------------------------------------

@app.get("/api/connection")
@login_required
def api_connection():
    config = moonraker.load_config()

    return jsonify({
        "ip": config.get("ip", ""),
        "has_api_key": bool(config.get("api_key"))
    })


@app.post("/api/settings/connection")
@login_required
def api_save_connection():
    data = request.get_json(silent=True) or {}

    ip = str(data.get("ip", "")).strip()
    submitted_key = str(data.get("api_key", "")).strip()

    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return jsonify({
            "error": "Enter a valid Raspberry Pi IP address."
        }), 400

    try:
        moonraker.save_config(ip, submitted_key if submitted_key else None)
    except MoonrakerError as exc:
        return jsonify({"error": str(exc)}), 400

    status = get_machine_status()

    return jsonify({
        "saved": True,
        "machine": status
    })


# --------------------------------------------------
# BATCH CREATION, DELETION AND STOPPING
# --------------------------------------------------

@app.post("/api/batches")
@login_required
def api_create_batch():
    data = request.get_json(silent=True) or {}

    name = str(data.get("batch_name", "")).strip()
    operator = str(
        data.get("operator", session.get("username", ""))
    ).strip()

    media = str(data.get("media_type", "")).strip()

    sample_prefix = (
        str(data.get("sample_prefix", "SAMPLE")).strip()
        or "SAMPLE"
    )

    try:
        plate_count = int(data.get("plate_count", MAX_PLATES))
    except (TypeError, ValueError):
        plate_count = MAX_PLATES

    seconds, parsed_label = parse_exposure_seconds(data)

    if plate_count < MIN_PLATES or plate_count > MAX_PLATES:
        return jsonify({
            "error": f"Number of plates must be between {MIN_PLATES} and {MAX_PLATES}."
        }), 400

    if (
        not name
        or not media
        or seconds < 1
        or seconds > 7 * 24 * 3600
    ):
        return jsonify({
            "error": "Enter a batch name, media type and exposure duration between 1 second and 7 days."
        }), 400

    custom_plates = data.get("plates")
    custom_map = {}
    if isinstance(custom_plates, list):
        for item in custom_plates:
            if isinstance(item, dict):
                try:
                    p_num = int(item.get("plate_number", 0))
                    s_id = str(item.get("sample_id", "")).strip()
                    p_id = str(item.get("plate_id", "")).strip()
                    if 1 <= p_num <= plate_count:
                        custom_map[p_num] = {
                            "sample_id": s_id or f"{sample_prefix}-{p_num:02d}",
                            "plate_id": p_id or f"P{p_num:02d}"
                        }
                except (TypeError, ValueError):
                    continue

    with lock:
        if active_batch():
            return jsonify({
                "error": "A batch is already running. Complete or stop it before creating another."
            }), 409

        hw = query_hardware_signals()
        if not hw.get("connected"):
            return jsonify({
                "error": f"Hardware is disconnected: {hw.get('message', 'Check Raspberry Pi IP')}"
            }), 502

        if not hw.get("klipper_ready"):
            return jsonify({
                "error": f"Klipper is not ready (state: {hw.get('klipper_state')}). Run FIRMWARE_RESTART first."
            }), 409

        macro_command = build_macro_command(plate_count, seconds)
        batch_id = "B-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        start_time = datetime.now(timezone.utc)
        start_str = start_time.isoformat(timespec="seconds")

        label = parsed_label or f"{seconds} seconds"

        batch = {
            "batch_id": batch_id,
            "batch_name": name,
            "created_at": start_str,
            "operator": operator,
            "media_type": media,
            "exposure_seconds": seconds,
            "exposure_label": label,
            "notes": str(data.get("notes", "")).strip(),
            "total_plates": plate_count,
            "status": "RUNNING",
            "completed_at": ""
        }

        append_csv(BATCHES_FILE, BATCH_FIELDS, batch)

        for number in range(1, plate_count + 1):
            override = custom_map.get(number, {})
            default_plate_id = f"{batch_id}-P{number:02d}"
            raw_plate_id = override.get("plate_id") or default_plate_id
            final_plate_id = (
                raw_plate_id
                if raw_plate_id.startswith(batch_id)
                else f"{batch_id}-{raw_plate_id}"
            )

            plate = {
                "plate_id": final_plate_id,
                "batch_id": batch_id,
                "plate_number": number,
                "sample_id": override.get("sample_id") or f"{sample_prefix}-{number:02d}",
                "status": "RUNNING",
                "positioned_at": start_str,
                "timer_started_at": start_str,
                "timer_ends_at": "",
                "timer_completed_at": "",
                "lid_closed_at": "",
                "elapsed_seconds": "",
                "last_rotation_count": "",
                "last_direction": ""
            }

            append_csv(PLATES_FILE, PLATE_FIELDS, plate)

        gcode_message = f"Running {macro_command} on hardware until full completion."
        add_event(
            batch,
            None,
            "batch_created",
            details=f"{plate_count} plates; media={media}; exposure={label} ({seconds}s). {gcode_message}"
        )

        # Ensure timeout comfortably covers all plates' exposure dwells plus physical moves
        total_timeout = max(14400, (seconds * plate_count) + 3600)
        worker = threading.Thread(
            target=execute_macro_worker,
            args=(batch_id, macro_command, total_timeout),
            daemon=True
        )
        worker.start()

        return jsonify({
            "created": True,
            "batch_id": batch_id,
            "plate_count": plate_count,
            "exposure_seconds": seconds,
            "gcode_sent": True,
            "gcode_message": gcode_message
        })


@app.post("/api/batches/stop")
@login_required
def api_stop_batch():
    with lock:
        batch = active_batch()

        if not batch:
            return jsonify({
                "error": "There is no active batch."
            }), 404

        update_batch(
            batch["batch_id"],
            status="STOPPED",
            completed_at=utc_now()
        )

        add_event(
            batch,
            None,
            "batch_stopped",
            details="Stopped by dashboard operator."
        )

        return jsonify({"stopped": True})


@app.delete("/api/batches/<batch_id>")
@app.post("/api/batches/<batch_id>/delete")
@login_required
def api_delete_batch(batch_id):
    target_id = str(batch_id).strip()
    if not target_id:
        return jsonify({"error": "Invalid batch ID."}), 400

    with lock:
        batches = current_batch_rows()
        remaining_batches = [b for b in batches if b.get("batch_id") != target_id]

        if len(remaining_batches) == len(batches):
            return jsonify({"error": "Batch not found."}), 404

        remaining_plates = [p for p in current_plates() if p.get("batch_id") != target_id]
        remaining_events = [e for e in read_csv(EVENTS_FILE) if e.get("batch_id") != target_id]

        write_csv(BATCHES_FILE, BATCH_FIELDS, remaining_batches)
        write_csv(PLATES_FILE, PLATE_FIELDS, remaining_plates)
        write_csv(EVENTS_FILE, EVENT_FIELDS, remaining_events)

        return jsonify({"deleted": True, "batch_id": target_id})


# --------------------------------------------------
# HARDWARE COMPLETION / STATUS SIGNAL ENDPOINT
# --------------------------------------------------

@app.post("/api/motor/event")
def api_motor_event():
    data = request.get_json(silent=True) or {}

    token = os.environ.get("MACTUS_MOTOR_TOKEN", "")
    supplied = request.headers.get("X-Mactus-Motor-Token", "")

    if token and not hmac.compare_digest(token, supplied):
        return jsonify({
            "error": "Invalid motor-helper token."
        }), 403

    event_name = str(data.get("event", "")).strip()

    allowed_events = {
        "plate_completed",
        "batch_completed",
        "fault"
    }

    if event_name not in allowed_events:
        return jsonify({
            "error": "Unsupported hardware event."
        }), 400

    with lock:
        batch = active_batch()

        if not batch:
            return jsonify({
                "ignored": True,
                "reason": "No active batch."
            })

        try:
            batch_plate_count = int(batch.get("total_plates", MAX_PLATES) or MAX_PLATES)
        except (TypeError, ValueError):
            batch_plate_count = MAX_PLATES

        if event_name == "batch_completed":
            complete_batch_from_hardware(batch["batch_id"], "Hardware signaled batch completion.")
            return jsonify({"accepted": True, "batch_status": "COMPLETED"})

        try:
            number = int(data.get("plate_number", 0) or 0)
        except (TypeError, ValueError):
            number = 0

        if number < 1 or number > batch_plate_count:
            return jsonify({
                "error": f"plate_number must be between 1 and {batch_plate_count}."
            }), 400

        plate = plate_for(batch["batch_id"], number)
        if not plate:
            return jsonify({"error": "Plate not found."}), 404

        add_event(batch, plate, event_name, details=str(data.get("details", "")))

        if event_name == "fault":
            update_plate(batch["batch_id"], number, status="FAULT")
            return jsonify({"accepted": True, "status": "FAULT"})

        if event_name == "plate_completed":
            done_ts = utc_now()
            update_plate(
                batch["batch_id"],
                number,
                status="COMPLETED",
                timer_completed_at=done_ts,
                lid_closed_at=done_ts
            )

            latest_plates = [
                p for p in current_plates()
                if p["batch_id"] == batch["batch_id"]
            ]
            if latest_plates and all(p["status"] == "COMPLETED" for p in latest_plates):
                update_batch(batch["batch_id"], status="COMPLETED", completed_at=done_ts)

        updated_plate = plate_for(batch["batch_id"], number)
        return jsonify({
            "accepted": True,
            "plate_status": updated_plate["status"]
        })


# --------------------------------------------------
# RUN HISTORY AND CSV EXPORT
# --------------------------------------------------

@app.get("/api/history")
@login_required
def api_history():
    batches = [
        {**batch, "time_taken": compute_batch_time_taken(batch)}
        for batch in reversed(current_batch_rows())
    ]

    return jsonify({"batches": batches})


@app.get("/api/export/<kind>")
@login_required
def api_export(kind):
    from flask import send_file

    paths = {
        "batches": BATCHES_FILE,
        "plates": PLATES_FILE,
        "events": EVENTS_FILE
    }

    if kind not in paths:
        return jsonify({
            "error": "Unknown export."
        }), 404

    return send_file(
        paths[kind],
        as_attachment=True,
        download_name=f"mactus_{kind}.csv",
        mimetype="text/csv"
    )


# --------------------------------------------------
# USER ACCOUNT MANAGEMENT
# --------------------------------------------------

@app.get("/api/users")
@admin_required
def api_list_users():
    users = read_csv(USERS_FILE)

    safe_users = [
        {
            "username": user["username"],
            "role": user.get("role", "operator")
        }
        for user in users
    ]

    return jsonify({"users": safe_users})


@app.post("/api/users/create")
@admin_required
def api_create_user():
    data = request.get_json(silent=True) or {}

    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))

    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        return jsonify({
            "error": "User ID must be 3–32 characters and contain only letters, numbers, dots, underscores or hyphens."
        }), 400

    if len(password) < 10:
        return jsonify({
            "error": "Password must contain at least 10 characters."
        }), 400

    users = read_csv(USERS_FILE)

    if any(user["username"].lower() == username.lower() for user in users):
        return jsonify({
            "error": "This user ID already exists."
        }), 409

    salt = secrets.token_hex(16)

    users.append({
        "username": username,
        "salt": salt,
        "password_hash": hash_password(password, salt),
        "role": "operator"
    })

    write_csv(USERS_FILE, USER_FIELDS, users)

    add_event(
        None,
        None,
        "user_created",
        details=f"New operator account created: {username}"
    )

    return jsonify({
        "created": True,
        "message": "New user account created."
    }), 201


@app.post("/api/users/reset-password")
@admin_required
def api_reset_user_password():
    data = request.get_json(silent=True) or {}

    username = str(data.get("username", "")).strip()
    new_password = str(data.get("password", ""))

    if not username:
        return jsonify({
            "error": "Select an existing user ID."
        }), 400

    if len(new_password) < 10:
        return jsonify({
            "error": "Password must contain at least 10 characters."
        }), 400

    users = read_csv(USERS_FILE)

    for user in users:
        if user["username"] == username:
            salt = secrets.token_hex(16)

            user["salt"] = salt
            user["password_hash"] = hash_password(new_password, salt)

            write_csv(USERS_FILE, USER_FIELDS, users)

            add_event(
                None,
                None,
                "user_password_reset",
                details=f"Password reset for user: {username}"
            )

            return jsonify({
                "reset": True,
                "message": "Password reset successfully."
            })

    return jsonify({
        "error": "The selected user ID does not exist."
    }), 404


@app.post("/api/users/change-password")
@login_required
def api_change_password():
    data = request.get_json(silent=True) or {}

    old_password = str(data.get("old_password", ""))
    new_password = str(data.get("new_password", ""))

    if len(new_password) < 10:
        return jsonify({
            "error": "New password must contain at least 10 characters."
        }), 400

    users = read_csv(USERS_FILE)

    for user in users:
        if user["username"] == session["username"]:
            candidate = hash_password(old_password, user["salt"])

            if not hmac.compare_digest(candidate, user["password_hash"]):
                return jsonify({
                    "error": "Current password is incorrect."
                }), 400

            salt = secrets.token_hex(16)

            user["salt"] = salt
            user["password_hash"] = hash_password(new_password, salt)

            write_csv(USERS_FILE, USER_FIELDS, users)

            return jsonify({"changed": True})

    return jsonify({
        "error": "User not found."
    }), 404


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=5000,
        debug=False
    )