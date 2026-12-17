import os, json, uuid, time, smtplib, requests
import csv, io, re, threading, psutil
from pathlib import Path
from zoneinfo import ZoneInfo
from fastapi import BackgroundTasks, Request
from base64 import b64encode
from secrets import compare_digest
from fastapi.responses import JSONResponse, Response
from pydantic import Field
from datetime import datetime
from email.message import EmailMessage
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
import asyncio
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

app = FastAPI(title="Addsoft I3C Central NOC Incident Engine")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)

EVIDENCE_DIR = os.getenv("EVIDENCE_DIR", "/evidence")
DB_FILE = f"{EVIDENCE_DIR}/incidents_db.json"
os.makedirs(EVIDENCE_DIR, exist_ok=True)

SMTP_HOST = os.getenv("SMTP_HOST", "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASS = os.getenv("SMTP_PASS", "")
ALERT_EMAIL_TO = os.getenv("ALERT_EMAIL_TO", "")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
NOC_PUBLIC_HOST = os.getenv("NOC_PUBLIC_HOST", "u3cnoc.addsoft.local")

ZONE_METADATA = {
    "CTC_OFFICE_01": {
        "zone": "Zone 1: Cuttack Core & NH-16",
        "corridor": "Link Road - Badambadi - OMP Square",
        "coords": "20.4625 N, 85.8830 E",
    },
    "BBSR_SOUTH_01": {
        "zone": "Zone 2: Bhubaneswar & Rasulgarh",
        "corridor": "Vani Vihar - Patia - Nandankanan Rd",
        "coords": "20.2961 N, 85.8245 E",
    },
}


def send_email_alert(subject: str, body: str, snap_path: str = None):
    if not (SMTP_HOST and ALERT_EMAIL_TO):
        return
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = SMTP_USER or "noc-alerts@addsoft.local"
        msg["To"] = ALERT_EMAIL_TO
        msg.set_content(body)
        if snap_path and os.path.exists(snap_path):
            with open(snap_path, "rb") as f:
                msg.add_attachment(
                    f.read(),
                    maintype="image",
                    subtype="jpeg",
                    filename=os.path.basename(snap_path),
                )
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as s:
            if SMTP_USER and SMTP_PASS:
                s.starttls()
                s.login(SMTP_USER, SMTP_PASS)
            s.send_message(msg)
    except Exception as e:
        print(f"[WARN] SMTP dispatch error: {type(e).__name__}", flush=True)


def send_telegram_alert(caption: str, snap_path: str = None):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        return
    try:
        if snap_path and os.path.exists(snap_path):
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
            with open(snap_path, "rb") as photo:
                requests.post(
                    url,
                    data={"chat_id": TELEGRAM_CHAT_ID, "caption": caption},
                    files={"photo": photo},
                    timeout=10,
                )
        else:
            url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
            requests.post(
                url, json={"chat_id": TELEGRAM_CHAT_ID, "text": caption}, timeout=10
            )
    except Exception as e:
        print(f"[WARN] Telegram dispatch error: {type(e).__name__}", flush=True)


IST = ZoneInfo("Asia/Kolkata")
lock = threading.RLock()
root = Path(EVIDENCE_DIR)
locations = json.loads(os.getenv("CAMERA_LOCATIONS", "{}"))
heartbeat = {}
api_ms = None
subscribers = {}
subscriber_lock = threading.Lock()


def notify_dashboards(record):
    # Ingestion runs in a worker thread, so schedule writes on the subscriber loop.
    message = "data: " + json.dumps(record) + "\n\n"

    def push(queue):
        if queue.full():
            queue.get_nowait()  # Polling reconciles missed events.
        queue.put_nowait(message)

    with subscriber_lock:
        for queue, loop in subscribers.items():
            try:
                loop.call_soon_threadsafe(push, queue)
            except RuntimeError:
                continue  # Event loop shut down during disconnect.


@app.get("/api/incident-stream", response_class=StreamingResponse)
async def incident_stream():
    """Push newly saved incidents to connected NOC dashboards."""
    async def events():
        queue = asyncio.Queue(maxsize=64)
        with subscriber_lock:
            subscribers[queue] = asyncio.get_running_loop()
        try:
            yield "retry: 2000\n\n"
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            with subscriber_lock:
                subscribers.pop(queue, None)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})



def stamp(epoch=None):
    return datetime.fromtimestamp(
        time.time() if epoch is None else epoch, IST
    ).isoformat()


@app.middleware("http")
async def access(request: Request, call_next):
    global api_ms
    start = time.monotonic()
    edge = request.url.path in {
        "/api/accident-alert",
        "/api/upload-evidence",
        "/api/heartbeat",
    }
    key = os.getenv("EDGE_KEY" if edge else "OPERATOR_KEY")
    if key and not compare_digest(
        request.headers.get("X-U3C-Key", "").encode(), key.encode()
    ):
        expected = "Basic " + b64encode(("operator:" + key).encode()).decode()
        if edge or not compare_digest(
            request.headers.get("Authorization", "").encode(), expected.encode()
        ):
            return JSONResponse(
                {"detail": "Access denied"},
                status_code=401,
                headers={} if edge else {"WWW-Authenticate": 'Basic realm="U3C"'},
            )
    result = await call_next(request)
    api_ms = round((time.monotonic() - start) * 1000, 2)
    return result


def load_incidents():
    with lock:
        if not os.path.exists(DB_FILE):
            return []
        with open(DB_FILE, encoding="utf8") as f:
            rows = json.load(f)
        for r in rows:
            r.setdefault(
                "is_simulated", bool(r.get("injection_id") or r["id"].endswith("-DEMO"))
            )
            if "epoch" in r:
                r["timestamp"] = stamp(r["epoch"])
        return rows


def save_incidents(rows):
    tmp = DB_FILE + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(rows, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, DB_FILE)


def store_media(upload, suffix):
    name = uuid.uuid4().hex + suffix
    path = root / name
    limit = (5 if suffix == ".jpg" else 128) * 1024**2
    first = upload.file.read(12)
    if not (
        first.startswith(b"\xff\xd8\xff") if suffix == ".jpg" else first[4:8] == b"ftyp"
    ):
        raise HTTPException(415, "Expected JPEG or MP4")
    try:
        with path.open("xb") as out:
            out.write(first)
            while chunk := upload.file.read(1024**2):
                if out.tell() + len(chunk) > limit:
                    raise HTTPException(413, "Media too large")
                out.write(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return name


class Detection(BaseModel):
    cyclist_fall: bool = False
    event_type: Optional[str] = None
    person_count: Optional[int] = Field(None, ge=0)
    model_name: Optional[str] = None
    model_version: Optional[str] = None
    inference_engine: Optional[str] = None
    vehicle_detection_confidence: Optional[float] = Field(None, ge=0, le=1)
    vehicle_count: Optional[int] = Field(None, ge=0)
    vehicle_types: list[str] = []
    collision_score: Optional[float] = Field(None, ge=0, le=1)


@app.post("/api/accident-alert")
def receive_alert(
    tasks: BackgroundTasks,
    site_id: str = Form(...),
    camera_id: str = Form(...),
    timestamp: float = Form(...),
    injection_id: str = Form(""),
    snapshot: UploadFile = File(None),
    event_id: str = Form(""),
    is_simulated: bool = Form(False),
    metadata: str = Form("{}"),
):
    if not all(re.fullmatch(r"[\w.-]{1,100}", v) for v in (site_id, camera_id)):
        raise HTTPException(422, "Invalid site or camera")
    try:
        dt = datetime.fromtimestamp(timestamp, IST)
        extra = Detection.model_validate_json(metadata).model_dump()
    except (ValueError, OverflowError, OSError):
        raise HTTPException(422, "Invalid timestamp or metadata")
    crowd = extra.pop("event_type") == "crowd_alert"
    if crowd and (extra["person_count"] or 0) < 6:
        raise HTTPException(422, "A crowd alert requires at least six people")
    demo = bool(injection_id or is_simulated)
    event = injection_id or event_id or f"legacy-{timestamp}"
    key = (site_id, camera_id, demo, event)
    with lock:
        rows = load_incidents()
        for r in reversed(rows):
            if (
                r["site_id"],
                r["camera_id"],
                r["is_simulated"],
                r.get("injection_id")
                or r.get("event_id")
                or f"legacy-{r.get('epoch')}",
            ) == key:
                return {"status": "duplicate_ignored", "incident_id": r["id"]}
        snap = store_media(snapshot, ".jpg") if snapshot else None
        inc_id = "INC-" + uuid.uuid4().hex.upper()
        path = f"live_{site_id}_{camera_id}" + ("_demo" if demo else "")
        url = f"http://{NOC_PUBLIC_HOST}:8889/{path}/"
        meta = ZONE_METADATA.get(
            site_id, {"zone": "Unknown", "corridor": "Unknown", "coords": "Unknown"}
        )
        loc = locations.get(f"{site_id}/{camera_id}", {})
        lat, lon = loc.get("latitude"), loc.get("longitude")
        if lat is not None and lon is not None:
            lat, lon = float(lat), float(lon)
        else:
            lat = lon = None
        kind = "crowd_alert" if crowd else ("simulation" if demo else "suspected_collision")
        record = dict(
            extra,
            **meta,
            id=inc_id,
            event_id=event,
            event_type=kind,
            is_simulated=demo,
            site_id=site_id,
            camera_id=camera_id,
            latitude=lat,
            longitude=lon,
            timestamp=dt.isoformat(),
            epoch=dt.timestamp(),
            injection_id=injection_id,
            snapshot=snap,
            video=None,
            stream_path=path,
            live_url=url,
            status="NEW",
            priority="HIGH" if crowd else "CRITICAL",
            operator=None,
            dispatch_unit=None,
            notes="",
            history=[{"ts": stamp(), "action": kind}],
        )
        rows.append(record)
        save_incidents(rows)
        notify_dashboards(record)
    if not demo and os.getenv("ENABLE_EXTERNAL_ALERTS") == "1":
        title = f"Crowd alert ({extra['person_count']} people)" if crowd else "Suspected collision"
        if not crowd and extra["cyclist_fall"]:
            title = "Suspected cyclist fall"
        text = f"{title} {inc_id} {site_id}/{camera_id} {dt.isoformat()} {url}"
        image = str(root / snap) if snap else None
        tasks.add_task(send_telegram_alert, text, image)
        tasks.add_task(send_email_alert, f"{title} {inc_id}", text, image)
    return {"status": "received", "incident_id": inc_id, "live_url": url}


@app.get("/api/incidents")
def list_incidents():
    return {"incidents": load_incidents()[::-1]}


def find(rows, inc_id):
    for row in rows:
        if row["id"] == inc_id:
            return row
    raise HTTPException(404, "Unknown incident")


@app.get("/api/incidents/{inc_id}")
def details(inc_id: str):
    return find(load_incidents(), inc_id)


@app.post("/api/test-incident")
def drill(tasks: BackgroundTasks):
    result = receive_alert(
        tasks,
        "CTC_OFFICE_01",
        "cam_64",
        time.time(),
        uuid.uuid4().hex,
        None,
        "",
        True,
        "{}",
    )
    return {"status": "created", "incident": details(result["incident_id"])}


class TriageUpdate(BaseModel):
    action: str = ""
    operator: str = Field("NOC Supervisor", min_length=1, max_length=100)
    dispatch_unit: Optional[str] = Field(None, max_length=150)
    notes: Optional[str] = Field("", max_length=2000)


steps = {
    "acknowledge": ({"NEW", "ACKNOWLEDGED", "VERIFIED", "DISPATCHED", "RESOLVED"}, "ACKNOWLEDGED"),
    "verify": ({"NEW", "ACKNOWLEDGED", "VERIFIED", "DISPATCHED", "RESOLVED"}, "VERIFIED"),
    "dispatch": ({"NEW", "ACKNOWLEDGED", "VERIFIED", "DISPATCHED", "RESOLVED"}, "DISPATCHED"),
    "resolve": ({"NEW", "ACKNOWLEDGED", "VERIFIED", "DISPATCHED", "RESOLVED"}, "RESOLVED"),
    "close": ({"NEW", "ACKNOWLEDGED", "VERIFIED", "DISPATCHED", "RESOLVED"}, "CLOSED"),
    "reject": ({"NEW", "ACKNOWLEDGED", "VERIFIED", "DISPATCHED", "RESOLVED"}, "REJECTED"),
    "escalate": ({"NEW", "ACKNOWLEDGED", "VERIFIED", "DISPATCHED", "RESOLVED"}, "ESCALATED"),
}


@app.post("/api/incidents/{inc_id}/triage")
def update_incident_triage(inc_id: str, body: TriageUpdate):
    with lock:
        rows = load_incidents()
        r = find(rows, inc_id)
        if body.action not in steps:
            raise HTTPException(400, "Invalid action")
        allowed, target = steps[body.action]
        if r["status"] not in allowed:
            raise HTTPException(409, "Invalid transition from " + r["status"])
        now = time.time()
        ts = stamp(now)
        r.update(status=target, operator=body.operator)
        if body.notes:
            r["notes"] = body.notes
        if target == "ACKNOWLEDGED":
            r.update(acknowledged_at=ts, response_seconds=round(now - r["epoch"], 3))
        if target == "RESOLVED":
            r["resolved_at"] = ts
        if target in {"DISPATCHED", "ESCALATED"}:
            r.update(
                dispatch_unit=body.dispatch_unit or "Unassigned",
                dispatch_simulated=True,
            )
        label = ("SIMULATED " if target in {"DISPATCHED", "ESCALATED"} else "") + target
        r["history"].append(
            {"ts": ts, "action": f"{label} by {body.operator}", "notes": body.notes}
        )
        save_incidents(rows)
        return {"status": "updated", "incident": r}


def register(action):
    def transition(inc_id: str, body: TriageUpdate = TriageUpdate()):
        return update_incident_triage(
            inc_id, body.model_copy(update={"action": action})
        )

    app.add_api_route(
        "/api/incidents/{inc_id}/" + action,
        transition,
        name=action,
        methods=["POST" if action == "dispatch" else "PATCH"],
    )


for action in steps:
    register(action)


@app.get("/api/evidence/{filename}")
def evidence(filename: str):
    path = root / filename
    if (
        path.parent != root
        or path.suffix.lower() not in {".jpg", ".mp4"}
        or not path.is_file()
        or path.is_symlink()
    ):
        raise HTTPException(404, "Evidence unavailable")
    return FileResponse(path)


@app.post("/api/upload-evidence")
def upload_evidence(
    site_id: str = Form(...),
    camera_id: str = Form(...),
    video: UploadFile = File(...),
    incident_id: str = Form(""),
):
    name = store_media(video, ".mp4")
    if incident_id:
        with lock:
            rows = load_incidents()
            try:
                r = find(rows, incident_id)
                if (site_id, camera_id) != (r["site_id"], r["camera_id"]):
                    raise HTTPException(409, "Camera mismatch")
                if r.get("video"):
                    (root / name).unlink()
                    name = r["video"]
                else:
                    r["video"] = name
                    save_incidents(rows)
            except Exception:
                (root / name).unlink(missing_ok=True)
                raise
    return {"status": "archived", "file": str(root / name)}


@app.post("/api/heartbeat")
def beat(data: dict):
    if (
        not isinstance(data.get("site_id"), str)
        or not isinstance(data.get("cameras"), list)
        or not isinstance(data.get("metrics", {}), dict)
        or any(
            not isinstance(c, dict)
            or not isinstance(c.get("online"), bool)
            or not isinstance(c.get("camera_id"), str)
            for c in data["cameras"]
        )
    ):
        raise HTTPException(422, "Invalid heartbeat")
    heartbeat[data["site_id"]] = (time.time(), data)
    return {"status": "received"}


@app.get("/api/cameras")
def cameras():
    result = []
    for site, (at, data) in heartbeat.copy().items():
        for c in data["cameras"]:
            online = time.time() - at < 16 and c["online"]
            result.append(
                dict(
                    c,
                    site_id=site,
                    online=online,
                    last_heartbeat=stamp(at),
                    stream_available=online,
                )
            )
    return {"cameras": result}


@app.get("/api/cameras/{camera_id}/status")
def camera(camera_id: str, site_id: Optional[str] = None):
    for c in cameras()["cameras"]:
        if c["camera_id"] == camera_id and (not site_id or site_id == c["site_id"]):
            return c
    raise HTTPException(404, "Unknown camera")


@app.get("/api/health")
@app.get("/api/system/status")
def health():
    return dict(
        noc="online",
        cpu=psutil.cpu_percent(),
        ram=psutil.virtual_memory().percent,
        disk=psutil.disk_usage(EVIDENCE_DIR).percent,
        api_ms=api_ms,
        edges={
            site: dict(d.get("metrics", {}), online=time.time() - at < 16)
            for site, (at, d) in heartbeat.copy().items()
        },
    )


@app.get("/api/analytics")
def analytics():
    rows = load_incidents()
    values = [r["response_seconds"] for r in rows if "response_seconds" in r]
    cams = cameras()["cameras"]
    online = sum(c["online"] for c in cams)
    return dict(
        total=len(rows),
        active=sum(r["status"] not in {"RESOLVED", "CLOSED", "REJECTED"} for r in rows),
        critical=sum(r["priority"] == "CRITICAL" for r in rows),
        resolved=sum(r["status"] in {"RESOLVED", "CLOSED"} for r in rows),
        online=online,
        offline=len(cams) - online,
        avg_ack_s=round(sum(values) / len(values), 1) if values else None,
    )


@app.get("/api/reports")
def report():
    buf = io.StringIO()
    writer = csv.writer(buf)
    fields = "id timestamp site_id camera_id status priority is_simulated response_seconds event_type person_count".split()
    writer.writerow(fields)
    for r in load_incidents():
        writer.writerow([r.get(k) for k in fields])
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=incidents.csv"},
    )
