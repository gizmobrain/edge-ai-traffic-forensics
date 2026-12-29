"""Local development & preview server for Edge AI Traffic Forensics (UCCC UI + APIs)."""

import hmac
import json
import os
import re
import socket
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import cv2
import numpy as np
import requests as http_requests
from flask import Flask, Response, abort, jsonify, make_response, redirect, request, send_file, send_from_directory

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EDGE_HOST = os.getenv("EDGE_HOST", "192.168.3.236")
_edge_probe_cache = {"ts": 0.0, "ok": False}
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.txt")
RUNTIME_DIR = os.path.join(BASE_DIR, ".local_runtime")
CLIPS_DIR = os.path.join(RUNTIME_DIR, "clips")
EVIDENCE_DIR = os.path.join(RUNTIME_DIR, "evidence")
DB_FILE = os.path.join(EVIDENCE_DIR, "incidents_db.json")
active_sessions = {}
auth_lock = threading.Lock()

os.makedirs(CLIPS_DIR, exist_ok=True)
os.makedirs(EVIDENCE_DIR, exist_ok=True)

ACTIVE_CAMS = [
    4, 7, 9, 11, 12, 22, 23,
    27, 28, 29, 31, 32, 35, 36,
    37, 40, 41, 42, 44, 46, 48,
    49, 51, 55, 59, 60, 62, 64,
]

SITE_ID = "CTC_OFFICE_01"
ZONE_META = {
    "CTC_OFFICE_01": {
        "zone": "Zone 1: Cuttack Core & NH-16",
        "corridor": "Link Road - Badambadi - OMP Square",
        "coords": "20.4625 N, 85.8830 E",
    }
}

state_lock = threading.Lock()
cam_modes = {ch: "muted" for ch in ACTIVE_CAMS}
active_injections = {}
latest_boxes = {ch: [] for ch in ACTIVE_CAMS}


def _find_ffmpeg():
    """Return imageio_ffmpeg binary path if available, else None."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _ensure_sample_clip(filename="sample-collision-demo.mp4"):
    """Create a normalized 720p H.264 sample crash clip locally if none exist."""
    existing = [f for f in os.listdir(CLIPS_DIR) if f.lower().endswith(".mp4")]
    if existing:
        return existing[0]

    out_path = os.path.join(CLIPS_DIR, filename)
    raw_path = os.path.join(RUNTIME_DIR, f"raw_{filename}")
    ffmpeg_exe = _find_ffmpeg()

    width, height, fps, total_frames = 640, 360, 15, 75
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(raw_path, fourcc, fps, (width, height))
    for idx in range(total_frames):
        frame = np.zeros((height, width, 3), dtype=np.uint8)
        frame[:] = (24, 18, 16)
        cv2.line(frame, (0, 260), (width, 260), (70, 80, 95), 2)
        x_car1 = min(270, 40 + idx * 6)
        x_car2 = max(310, 540 - idx * 5)
        cv2.rectangle(frame, (x_car1, 185), (x_car1 + 80, 240), (248, 189, 56), -1)
        cv2.rectangle(frame, (x_car2, 185), (x_car2 + 85, 240), (60, 80, 240), -1)
        if idx >= 35:
            cv2.putText(
                frame,
                "COLLISION DETECTED (SIMULATED)",
                (115, 95),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.75,
                (40, 40, 255),
                2,
            )
            cv2.rectangle(frame, (x_car1 - 8, 175), (x_car2 + 92, 250), (30, 30, 240), 3)
        else:
            cv2.putText(
                frame,
                "UCCC EDGE AI · SINGLE-SHOT CLIP",
                (135, 95),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (200, 220, 240),
                2,
            )
        writer.write(frame)
    writer.release()

    if ffmpeg_exe:
        cmd = [
            ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
            "-i", raw_path,
            "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=25",
            "-c:v", "libx264", "-profile:v", "baseline", "-level", "3.1",
            "-pix_fmt", "yuv420p", "-g", "25", "-bf", "0", "-an", out_path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if os.path.exists(raw_path):
            os.remove(raw_path)
        if res.returncode == 0 and os.path.exists(out_path):
            return filename

    os.replace(raw_path, out_path)
    return filename


def _load_incidents():
    """Load incidents from local JSON store, seeding historical records if absent."""
    if not os.path.exists(DB_FILE):
        now = time.time()
        seed = [
            {
                "id": "INC-101754-DEMO",
                "site_id": SITE_ID,
                "camera_id": "cam_28",
                "zone": ZONE_META[SITE_ID]["zone"],
                "corridor": "Badambadi Square · NH-16 Approach",
                "coords": "20.4608 N, 85.8794 E",
                "timestamp": datetime.fromtimestamp(now - 3600).strftime("%Y-%m-%d %H:%M:%S"),
                "epoch": now - 3600,
                "injection_id": "seed_ack_1",
                "snapshot": None,
                "stream_path": "live_CTC_OFFICE_01_cam_28",
                "live_url": "http://127.0.0.1:8090/noc/",
                "status": "ACKNOWLEDGED",
                "priority": "CRITICAL",
                "operator": "NOC Supervisor",
                "dispatch_unit": None,
                "notes": "Monitoring slow-moving lane obstruction",
                "history": [
                    {"ts": datetime.fromtimestamp(now - 3600).strftime("%Y-%m-%d %H:%M:%S"), "action": "AI Collision Triggered (Edge XPU)"},
                    {"ts": datetime.fromtimestamp(now - 3540).strftime("%Y-%m-%d %H:%M:%S"), "action": "Acknowledged by NOC Supervisor"},
                ],
            },
            {
                "id": "INC-093552-DEMO",
                "site_id": SITE_ID,
                "camera_id": "cam_41",
                "zone": ZONE_META[SITE_ID]["zone"],
                "corridor": "OMP Square · Flyover Entry",
                "coords": "20.4639 N, 85.8992 E",
                "timestamp": datetime.fromtimestamp(now - 7200).strftime("%Y-%m-%d %H:%M:%S"),
                "epoch": now - 7200,
                "injection_id": "seed_res_1",
                "snapshot": None,
                "stream_path": "live_CTC_OFFICE_01_cam_41",
                "live_url": "http://127.0.0.1:8090/noc/",
                "status": "RESOLVED",
                "priority": "CRITICAL",
                "operator": "NOC Supervisor",
                "dispatch_unit": "PCR Van + 108 Ambulance",
                "notes": "Scene cleared by traffic interceptor",
                "history": [
                    {"ts": datetime.fromtimestamp(now - 7200).strftime("%Y-%m-%d %H:%M:%S"), "action": "AI Collision Triggered (Edge XPU)"},
                    {"ts": datetime.fromtimestamp(now - 7120).strftime("%Y-%m-%d %H:%M:%S"), "action": "Escalated to PCR Van + 108 Ambulance by NOC Supervisor"},
                    {"ts": datetime.fromtimestamp(now - 6800).strftime("%Y-%m-%d %H:%M:%S"), "action": "Marked Resolved by NOC Supervisor"},
                ],
            },
        ]
        _save_incidents(seed)
        return seed
    try:
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _save_incidents(items):
    """Persist up to 200 recent incidents to local JSON store."""
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(items[-200:], f, indent=2)


def _create_incident_record(site_id, camera_id, now_ts, injection_id="", snapshot_bytes=None, snapshot_name=None, notes=""):
    """Append an incident with injection_id and cooldown deduplication."""
    incidents = _load_incidents()
    for inc in reversed(incidents[-20:]):
        if injection_id and inc.get("injection_id") == injection_id:
            return {"status": "duplicate_ignored", "incident_id": inc["id"]}, None
        if not injection_id and inc.get("site_id") == site_id and inc.get("camera_id") == camera_id and abs(now_ts - inc.get("epoch", 0)) < 25:
            return {"status": "cooldown_ignored", "incident_id": inc["id"]}, None

    ts_str = datetime.fromtimestamp(now_ts).strftime("%Y-%m-%d %H:%M:%S")
    snap_filename = None
    if snapshot_bytes:
        snap_filename = snapshot_name or f"{site_id}_{camera_id}_{int(now_ts)}.jpg"
        with open(os.path.join(EVIDENCE_DIR, snap_filename), "wb") as f:
            f.write(snapshot_bytes)

    meta = ZONE_META.get(site_id, ZONE_META[SITE_ID])
    stream_path = f"live_{site_id}_{camera_id}"
    inc_id = f"INC-{datetime.fromtimestamp(now_ts).strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    record = {
        "id": inc_id,
        "site_id": site_id,
        "camera_id": camera_id,
        "zone": meta["zone"],
        "corridor": meta["corridor"],
        "coords": meta["coords"],
        "timestamp": ts_str,
        "epoch": now_ts,
        "injection_id": injection_id,
        "snapshot": snap_filename,
        "stream_path": stream_path,
        "live_url": f"http://127.0.0.1:8090/noc/",
        "status": "NEW",
        "priority": "CRITICAL",
        "operator": None,
        "dispatch_unit": None,
        "notes": notes,
        "history": [{"ts": ts_str, "action": "AI Collision Triggered (Edge XPU)" if snapshot_bytes else "NOC Drill Incident Generated"}],
    }
    incidents.append(record)
    _save_incidents(incidents)
    return {"status": "received", "incident_id": inc_id}, record


def _build_snapshot_for_camera(ch):
    """Generate an annotated collision snapshot JPEG from local camera preview."""
    idx = ACTIVE_CAMS.index(ch) if ch in ACTIVE_CAMS else 0
    img_path = os.path.join(BASE_DIR, "images", f"wall-cam{(idx % 15) + 1}.jpg")
    frame = cv2.imread(img_path)
    if frame is None:
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = int(0.28 * w), int(0.32 * h), int(0.68 * w), int(0.76 * h)
    cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 0, 255), 3)
    cv2.putText(frame, f"COLLISION ALERT CAM {ch:02d} (0.94)", (x1, max(24, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (0, 0, 255), 2)
    ok, buf = cv2.imencode(".jpg", frame)
    return buf.tobytes() if ok else None


def _run_injection_worker(ch, inj_id, prev_mode, fire_alert):
    """Simulate 15s single-shot injection, bounding boxes, and automatic restore."""
    try:
        time.sleep(1.2)
        with state_lock:
            cur = active_injections.get(ch)
            if not cur or cur.get("injection_id") != inj_id:
                return
            latest_boxes[ch] = [
                {"x1": 0.28, "y1": 0.34, "x2": 0.56, "y2": 0.74, "label": "accident", "conf": 0.94, "alert": True},
                {"x1": 0.50, "y1": 0.40, "x2": 0.72, "y2": 0.72, "label": "car", "conf": 0.89, "alert": True},
            ]
            if fire_alert and not cur.get("triggered"):
                cur["triggered"] = True
                snap = _build_snapshot_for_camera(ch)
                _create_incident_record(SITE_ID, f"cam_{ch}", time.time(), injection_id=inj_id, snapshot_bytes=snap)

        deadline = time.time() + 14.0
        while time.time() < deadline:
            with state_lock:
                cur = active_injections.get(ch)
                if not cur or cur.get("injection_id") != inj_id:
                    break
            time.sleep(0.25)
    finally:
        with state_lock:
            cur = active_injections.get(ch)
            if cur and cur.get("injection_id") == inj_id:
                active_injections.pop(ch, None)
            latest_boxes[ch] = []
            cam_modes[ch] = prev_mode


def _verify_credentials(username, password):
    """Match username and password against credentials.txt."""
    if not os.path.exists(CREDENTIALS_FILE):
        return False
    try:
        with open(CREDENTIALS_FILE, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or ":" not in line:
                    continue
                stored_user, stored_pass = line.split(":", 1)
                if hmac.compare_digest(stored_user.strip(), username) and hmac.compare_digest(stored_pass.strip(), password):
                    return True
    except Exception:
        return False
    return False


def _current_user():
    """Return authenticated username from cookie or header, or None."""
    token = request.cookies.get("uccc_session") or request.headers.get("X-Auth-Token", "")
    with auth_lock:
        return active_sessions.get(token)


app = Flask(__name__)


@app.route("/")
@app.route("/login-edge.html")
def serve_login():
    """Serve the UCCC Edge AI Login page first."""
    return send_from_directory(BASE_DIR, "login-edge.html")


@app.route("/u3cedge")
@app.route("/u3cedge.html")
@app.route("/demo-wall.html")
@app.route("/federated-demo-wall.html")
def serve_demo_wall():
    """Serve the U3C Edge camera wall only after login."""
    if not _current_user():
        return redirect("/login-edge.html")
    return send_from_directory(BASE_DIR, "u3cedge.html")


@app.route("/control/login", methods=["POST"])
def control_login():
    """Authenticate user against credentials.txt and set session cookie."""
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not _verify_credentials(username, password):
        return jsonify({"detail": "Invalid user ID or password."}), 401
    token = uuid.uuid4().hex
    with auth_lock:
        active_sessions[token] = username
    resp = make_response(jsonify({"ok": True, "username": username, "token": token}))
    resp.set_cookie("uccc_session", token, path="/", samesite="Lax")
    return resp


@app.route("/control/auth")
def control_auth():
    """Return current session authentication state."""
    user = _current_user()
    return jsonify({"authenticated": bool(user), "username": user})


@app.route("/control/logout", methods=["POST"])
def control_logout():
    """Clear active session and cookie."""
    token = request.cookies.get("uccc_session") or request.headers.get("X-Auth-Token", "")
    with auth_lock:
        active_sessions.pop(token, None)
    resp = make_response(jsonify({"ok": True}))
    resp.delete_cookie("uccc_session", path="/")
    return resp


@app.route("/css/<path:filename>")
def serve_css(filename):
    """Serve stylesheet assets."""
    return send_from_directory(os.path.join(BASE_DIR, "css"), filename)


@app.route("/images/<path:filename>")
def serve_images(filename):
    """Serve image assets."""
    return send_from_directory(os.path.join(BASE_DIR, "images"), filename)


@app.route("/noc/")
@app.route("/noc/index.html")
def serve_noc_wall():
    """Serve the UCCC Incident Relay Wall."""
    return send_from_directory(os.path.join(BASE_DIR, "noc"), "index.html")


@app.route("/noc/css/<path:filename>")
def serve_noc_css(filename):
    """Serve NOC CSS assets."""
    return send_from_directory(os.path.join(BASE_DIR, "noc", "css"), filename)


@app.route("/noc/images/<path:filename>")
def serve_noc_images(filename):
    """Serve NOC image assets."""
    return send_from_directory(os.path.join(BASE_DIR, "noc", "images"), filename)


def _edge_webrtc_reachable():
    """Return True if Edge MediaMTX WebRTC port 8889 is reachable (cached 10s)."""
    now = time.time()
    if now - _edge_probe_cache["ts"] < 10.0:
        return _edge_probe_cache["ok"]
    ok = False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1.0)
    try:
        sock.connect((EDGE_HOST, 8889))
        ok = True
    except Exception:
        ok = False
    finally:
        sock.close()
    _edge_probe_cache["ts"] = now
    _edge_probe_cache["ok"] = ok
    return ok


@app.route("/api/v3/paths/list")
def mediamtx_paths_list():
    """Proxy live MediaMTX /v3/paths/list from Edge node, or fallback to 28-cam list."""
    try:
        r = http_requests.get(f"http://{EDGE_HOST}:9997/v3/paths/list", params=request.args, timeout=2.5)
        if r.status_code == 200:
            return Response(r.content, status=200, content_type="application/json")
    except Exception:
        pass
    items = []
    for ch in ACTIVE_CAMS:
        items.append({"name": f"cam_{ch}_main", "ready": True})
        items.append({"name": f"cam_{ch}_sub", "ready": True})
    return jsonify({"items": items})


@app.route("/playback/list")
def playback_list():
    """Proxy NVR playback spans from Edge MediaMTX, or fallback locally."""
    try:
        r = http_requests.get(f"http://{EDGE_HOST}:9996/list", params=request.args, timeout=2.5)
        if r.status_code == 200:
            return Response(r.content, status=200, content_type="application/json")
    except Exception:
        pass
    now = datetime.now(timezone.utc)
    start = (now - timedelta(minutes=20)).isoformat()
    return jsonify([{"start": start, "duration": 1200}])


@app.route("/playback/get")
def playback_get():
    """Proxy NVR fMP4/MP4 recording from Edge MediaMTX, or fallback locally."""
    try:
        r = http_requests.get(f"http://{EDGE_HOST}:9996/get", params=request.args, stream=True, timeout=5)
        if r.status_code == 200:
            return Response(
                r.iter_content(chunk_size=65536),
                status=200,
                content_type=r.headers.get("Content-Type", "video/mp4"),
            )
    except Exception:
        pass
    clip = _ensure_sample_clip()
    return send_file(os.path.join(CLIPS_DIR, clip), mimetype="video/mp4")


@app.route("/control/state")
def control_state():
    """Return Edge AI camera modes, bounding boxes, clips, and active injections."""
    _ensure_sample_clip()
    clips = sorted([f for f in os.listdir(CLIPS_DIR) if f.lower().endswith(".mp4")])
    live_ok = _edge_webrtc_reachable()
    with state_lock:
        return jsonify({
            "modes": {str(k): v for k, v in cam_modes.items()},
            "boxes": {str(k): v for k, v in latest_boxes.items()},
            "clips": clips,
            "injections": {str(k): v for k, v in active_injections.items()},
            "device": "edge-webrtc" if live_ok else "local-preview",
            "local_preview": not live_ok,
            "webrtc_host": EDGE_HOST,
        })


@app.route("/control/mode/<int:ch>", methods=["POST"])
def control_set_mode(ch):
    """Set camera mode to muted, armed, or test."""
    if ch not in cam_modes:
        abort(404)
    data = request.get_json(silent=True) or {}
    mode = data.get("mode")
    if mode not in ("muted", "armed", "test"):
        abort(400)
    with state_lock:
        cam_modes[ch] = mode
    return jsonify({"ch": ch, "mode": mode})


@app.route("/control/mute-all", methods=["POST"])
def control_mute_all():
    """Mute all active cameras."""
    with state_lock:
        for ch in cam_modes:
            cam_modes[ch] = "muted"
    return jsonify({"status": "all_muted"})


@app.route("/control/clips/upload", methods=["POST"])
def control_upload_clip():
    """Upload and optionally normalize an MP4 crash clip."""
    if "file" not in request.files:
        return jsonify({"detail": "Missing file"}), 400
    f = request.files["file"]
    safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", f.filename or "clip.mp4")
    if not safe_name.lower().endswith(".mp4"):
        safe_name += ".mp4"
    out_path = os.path.join(CLIPS_DIR, safe_name)
    raw_path = os.path.join(RUNTIME_DIR, f"raw_{uuid.uuid4().hex[:8]}_{safe_name}")
    f.save(raw_path)

    ffmpeg_exe = _find_ffmpeg()
    if ffmpeg_exe:
        cmd = [
            ffmpeg_exe, "-y", "-hide_banner", "-loglevel", "error",
            "-i", raw_path,
            "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=25",
            "-c:v", "libx264", "-profile:v", "baseline", "-level", "3.1",
            "-pix_fmt", "yuv420p", "-g", "25", "-bf", "0", "-an", out_path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if os.path.exists(raw_path):
            os.remove(raw_path)
        if res.returncode != 0:
            return jsonify({"detail": f"FFmpeg normalize error: {res.stderr}"}), 500
    else:
        os.replace(raw_path, out_path)
    return jsonify({"clip": safe_name, "status": "normalized"})


@app.route("/control/clips/fetch-url", methods=["POST"])
def control_fetch_url():
    """Accept URL fetch request in local mode (downloads direct MP4 if possible)."""
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return jsonify({"detail": "Enter a valid http:// or https:// URL"}), 400
    return jsonify({"detail": "yt-dlp runs on edge node ctc-aicam; use Upload MP4 locally or sample clip."}), 400


@app.route("/control/clips/file/<clip_name>")
def control_serve_clip(clip_name):
    """Serve normalized crash clip MP4."""
    safe = os.path.basename(clip_name)
    path = os.path.join(CLIPS_DIR, safe)
    if not os.path.exists(path):
        abort(404)
    return send_file(path, mimetype="video/mp4")


@app.route("/control/clips/<clip_name>", methods=["DELETE"])
def control_delete_clip(clip_name):
    """Delete a saved crash clip."""
    safe = os.path.basename(clip_name)
    path = os.path.join(CLIPS_DIR, safe)
    if not os.path.exists(path):
        abort(404)
    os.remove(path)
    return jsonify({"status": "deleted", "clip": safe})


@app.route("/control/inject", methods=["POST"])
def control_inject():
    """Trigger a single-shot crash injection on a camera."""
    data = request.get_json(silent=True) or {}
    ch = int(data.get("ch", 0))
    clip = os.path.basename(data.get("clip", ""))
    auto_arm = bool(data.get("auto_arm", True))
    if ch not in cam_modes:
        return jsonify({"detail": "Camera not found"}), 404
    clip_path = os.path.join(CLIPS_DIR, clip)
    if not os.path.exists(clip_path):
        return jsonify({"detail": "Clip file not found"}), 404

    with state_lock:
        if ch in active_injections:
            return jsonify({"detail": "Injection already running on this camera"}), 409
        inj_id = uuid.uuid4().hex[:10]
        prev_mode = cam_modes[ch]
        if auto_arm and prev_mode == "muted":
            cam_modes[ch] = "armed"
        active_injections[ch] = {
            "injection_id": inj_id,
            "clip": clip,
            "clip_path": clip_path,
            "triggered": False,
            "started_at": time.time(),
        }
        fire_alert = (cam_modes[ch] == "armed" or auto_arm)

    threading.Thread(
        target=_run_injection_worker,
        args=(ch, inj_id, prev_mode, fire_alert),
        daemon=True,
    ).start()
    return jsonify({"status": "started", "ch": ch, "injection_id": inj_id, "mode": cam_modes[ch]})


@app.route("/control/inject/stop/<int:ch>", methods=["POST"])
def control_stop_inject(ch):
    """Immediately stop an active injection on a camera."""
    with state_lock:
        inj = active_injections.pop(ch, None)
        latest_boxes[ch] = []
    if not inj:
        return jsonify({"status": "not_running", "ch": ch})
    return jsonify({"status": "stopped", "ch": ch})


@app.route("/noc-api/api/incidents")
def noc_list_incidents():
    """Return all NOC incidents newest first."""
    return jsonify({"incidents": list(reversed(_load_incidents()))})


@app.route("/noc-api/api/incidents/<inc_id>/triage", methods=["POST"])
def noc_triage_incident(inc_id):
    """Update incident status (acknowledge / escalate / resolve) with audit trail."""
    body = request.get_json(silent=True) or {}
    action = body.get("action")
    operator = body.get("operator", "NOC Supervisor")
    dispatch_unit = body.get("dispatch_unit")
    notes = body.get("notes", "")
    incidents = _load_incidents()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for inc in incidents:
        if inc["id"] == inc_id:
            if action == "acknowledge":
                inc["status"] = "ACKNOWLEDGED"
                inc["operator"] = operator
                if notes:
                    inc["notes"] = notes
                inc["history"].append({"ts": now_str, "action": f"Acknowledged by {operator}"})
            elif action == "escalate":
                inc["status"] = "ESCALATED"
                inc["operator"] = operator
                inc["dispatch_unit"] = dispatch_unit or "PCR Van + 108 Ambulance"
                if notes:
                    inc["notes"] = notes
                inc["history"].append({"ts": now_str, "action": f"Escalated to {inc['dispatch_unit']} by {operator}"})
            elif action == "resolve":
                inc["status"] = "RESOLVED"
                inc["operator"] = operator
                if notes:
                    inc["notes"] = notes
                inc["history"].append({"ts": now_str, "action": f"Marked Resolved by {operator}"})
            else:
                return jsonify({"detail": "Invalid triage action"}), 400
            _save_incidents(incidents)
            return jsonify({"status": "updated", "incident": inc})
    return jsonify({"detail": "Incident not found"}), 404


@app.route("/noc-api/api/test-incident", methods=["POST"])
def noc_test_incident():
    """Generate a drill incident on CAM 64."""
    _, record = _create_incident_record(
        SITE_ID,
        "cam_64",
        time.time(),
        injection_id=f"demo_{int(time.time() * 1000)}",
        notes="Simulated NOC drill alert",
    )
    return jsonify({"status": "created", "incident": record})


@app.route("/noc-api/api/accident-alert", methods=["POST"])
def noc_receive_alert():
    """Receive an edge AI collision alert webhook."""
    site_id = request.form.get("site_id", SITE_ID)
    camera_id = request.form.get("camera_id", "cam_4")
    ts_raw = request.form.get("timestamp", "")
    inj_id = request.form.get("injection_id", "")
    now_ts = float(ts_raw) if ts_raw else time.time()
    snap = request.files.get("snapshot")
    snap_bytes = snap.read() if snap else None
    resp, _ = _create_incident_record(site_id, camera_id, now_ts, injection_id=inj_id, snapshot_bytes=snap_bytes)
    return jsonify(resp)


@app.route("/noc-api/api/evidence/<filename>")
def noc_get_evidence(filename):
    """Serve stored collision snapshot JPEG."""
    safe = os.path.basename(filename)
    path = os.path.join(EVIDENCE_DIR, safe)
    if not os.path.exists(path):
        abort(404)
    return send_file(path, mimetype="image/jpeg")


if __name__ == "__main__":
    _ensure_sample_clip()
    _load_incidents()
    print("[LOCAL RUNNER] Starting UCCC Edge AI + NOC server at http://127.0.0.1:8090/", flush=True)
    app.run(host="0.0.0.0", port=8090, debug=False, threaded=True)
