import json, psutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from contextlib import asynccontextmanager
from rules import CrowdTracker, Tracker, compute_iou
from delivery import enqueue, worker, HEADERS
import os, re, time, glob, uuid, threading, subprocess, requests, cv2
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
import uvicorn
from ultralytics import YOLO

ACTIVE_CAMS = [
    4,
    7,
    9,
    11,
    12,
    22,
    23,
    27,
    28,
    29,
    31,
    32,
    35,
    36,
    37,
    40,
    41,
    42,
    44,
    46,
    48,
    49,
    51,
    55,
    59,
    60,
    62,
    64,
]
NOC_STREAM_URL = os.getenv("NOC_STREAM_URL", "")
NOC_WEBHOOK = os.getenv("NOC_WEBHOOK", "")
SITE_ID = os.getenv("SITE_ID", "CTC_OFFICE_01")
PREVIEW = os.getenv("U3C_PREVIEW") == "1"
if PREVIEW:
    ACTIVE_CAMS = [4, 7, 9, 11, 12, 22, 23, 64]
OUTPUT_DIR = os.path.join(os.environ["EVIDENCE_DIR"], "queue") if PREVIEW else "/recordings/incidents"
CLIPS_DIR = "recordings/preview_clips" if PREVIEW else "/recordings/crash_clips"
FFMPEG = os.getenv("FFMPEG", "ffmpeg")
os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(CLIPS_DIR, exist_ok=True)

if not os.path.exists("yolov8n_openvino_model"):
    base_model = YOLO("yolov8n.pt")
    base_model.export(format="openvino")
    del base_model

DETECTOR_STARTED = time.time()
model = YOLO("yolov8n_openvino_model", task="detect")
INFER_DEVICE = os.getenv("INFER_DEVICE", "cpu")
print(
    f"[INFO] Starting {len(ACTIVE_CAMS)}-channel AI engine on OpenVINO device: {INFER_DEVICE}",
    flush=True,
)

# Per-camera control state: 'muted' (default), 'armed' (live alerts + NOC), 'test' (demo wall only)
cam_modes = {ch: "muted" for ch in ACTIVE_CAMS}
latest_frames = {}
latest_boxes = {ch: [] for ch in ACTIVE_CAMS}
frame_locks = {ch: threading.Lock() for ch in ACTIVE_CAMS}
trackers = {ch: Tracker() for ch in ACTIVE_CAMS}
crowds = {ch: CrowdTracker() for ch in ACTIVE_CAMS}
active_injections = {}
demo_results = {}
inject_lock = threading.RLock()
stop = threading.Event()
last_live = {}
fps = {}
latency = None
rois = json.loads(os.getenv("CAMERA_ROIS", "{}"))
confidence = float(os.getenv("VEHICLE_CONF", ".45"))
live_interval = 1 / max(4., min(15., float(os.getenv("LIVE_ANALYSIS_FPS", "6"))))
crowd_confidence = float(os.getenv("CROWD_CONF", ".23"))
relays = {}


def finish_demo(ch, source, status):
    with inject_lock:
        if active_injections.get(ch) is not source:
            return
        active_injections.pop(ch)
        latest_boxes[ch] = []
        demo_results[ch] = {
            "clip": source["clip"],
            "injection_id": source["injection_id"],
            "status": status,
            "triggered": source["triggered"],
            "collision_at": source.get("collision_at"),
            "rollover": source.get("rollover", False),
            "cyclist_falls": source.get("cyclist_falls", []),
            "crowd_count": source["crowd_count"],
            "samples": source["samples"],
            "finished_at": time.time(),
        }


def stream_reader(ch):
    url = f"rtsp://mediamtx:8554/cam_{ch}_sub"
    while not stop.is_set():
        with inject_lock:
            source = active_injections.get(ch)
        if PREVIEW and source is None:
            stop.wait(0.1)
            continue
        cap = None
        frames = 0
        failed = False
        try:
            cap = cv2.VideoCapture(
                source["clip_path"] if source else url,
                cv2.CAP_FFMPEG,
                [
                    cv2.CAP_PROP_OPEN_TIMEOUT_MSEC,
                    5000,
                    cv2.CAP_PROP_READ_TIMEOUT_MSEC,
                    5000,
                ],
            )
            if source:
                rate = cap.get(cv2.CAP_PROP_FPS) or 25
                play_start = time.monotonic()
            while not stop.is_set():
                ok, frame = cap.read()
                if not ok:
                    break
                now = time.time()
                offset = frames / rate if source else 0
                frames += 1
                if source and (frames - 1) % 3:
                    continue
                if source:
                    # Keep short impacts in the sample sequence even on a busy CPU.
                    # Only file playback may wait. Live readers always drain RTSP.
                    while (source["processed"] != source["position"]
                           and active_injections.get(ch) is source and not stop.is_set()):
                        stop.wait(0.01)
                    now = time.time()
                with inject_lock:
                    if source is not active_injections.get(ch):
                        break
                    if not source:
                        last_live[ch] = now
                    else:
                        source["position"] = offset
                    with frame_locks[ch]:
                        # Keep the wall clock for evidence. Motion needs a clock
                        # unaffected by system time corrections or inference latency.
                        observed = offset if source else time.monotonic()
                        latest_frames[ch] = (frame, now, source, offset, observed)
                if source:
                    stop.wait(max(0, play_start + (frames + 2) / rate - time.monotonic()))
        except Exception as exc:
            failed = True
            print("Reader", ch, type(exc).__name__, flush=True)
        finally:
            if cap is not None:
                cap.release()
        if source:
            # Give the final sample a chance to finish before restoring CCTV.
            deadline = time.monotonic() + 3
            while frames and time.monotonic() < deadline and not stop.is_set():
                with inject_lock:
                    if active_injections.get(ch) is not source or source["processed"] == source["position"]:
                        break
                stop.wait(0.02)
            status = "complete" if source["samples"] and not failed else "error"
            finish_demo(ch, source, status)
            continue
        with inject_lock:
            if source is active_injections.get(ch):
                latest_boxes[ch] = []
        stop.wait(1)


def draw_boxes_on_frame(frame, box_list):
    annotated = frame.copy()
    h, w = annotated.shape[:2]
    for b in box_list:
        x1, y1, x2, y2 = (
            int(b["x1"] * w),
            int(b["y1"] * h),
            int(b["x2"] * w),
            int(b["y2"] * h),
        )
        color = (0, 0, 255) if b.get("alert") else (56, 189, 248)
        cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
        cv2.putText(
            annotated,
            f"{b['label']} {b['conf']:.2f}",
            (x1, max(18, y1 - 6)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            color,
            2,
        )
    return annotated


def handle_accident(ch, at, frame, mode, source, boxes, vehicles, offset, crowd_count=0):
    inj_id = source["injection_id"] if source else ""
    cyclist = not crowd_count and any(b.get("cyclist_fall") for b in boxes)
    if inj_id and crowd_count:
        inj_id += "-crowd"
    elif inj_id and cyclist:
        inj_id += f"-cycle-{len(source['cyclist_falls'])}"
    demo = bool(source or mode == "test")
    event = inj_id or uuid.uuid4().hex
    metadata = dict(
        model_name="YOLOv8n",
        model_version="v8",
        inference_engine="OpenVINO",
        vehicle_count=len(vehicles),
        vehicle_types=sorted({b["label"] for b in vehicles}),
        vehicle_detection_confidence=max((b["conf"] for b in vehicles), default=None),
    )
    if crowd_count:
        metadata.update(event_type="crowd_alert", person_count=crowd_count)
    elif cyclist:
        metadata["cyclist_fall"] = True
    data = dict(
        site_id=SITE_ID,
        camera_id=f"cam_{ch}",
        timestamp=str(at),
        event_id=event,
        injection_id=inj_id,
        is_simulated=str(demo).lower(),
        metadata=json.dumps(metadata),
    )
    try:
        ok, buf = cv2.imencode(".jpg", draw_boxes_on_frame(frame, boxes))
        jpeg = buf.tobytes() if ok else None
    except cv2.error:
        jpeg = None
    notify = source["send_to_noc"] if source else mode == "armed"
    if NOC_WEBHOOK and notify:
        enqueue(
            OUTPUT_DIR,
            data,
            jpeg,
            source["clip_path"] if source else None,
            offset,
        )
    elif jpeg:
        Path(OUTPUT_DIR, event + ".jpg").write_bytes(jpeg)
    if NOC_STREAM_URL and (not source or notify):
        target = f"{NOC_STREAM_URL}_{SITE_ID}_cam_{ch}" + ("_demo" if demo else "")
        cmd = ["ffmpeg", "-nostdin", "-loglevel", "error"]
        cmd += (
            ["-stream_loop", "-1", "-re", "-i", source["clip_path"]]
            if source
            else ["-rtsp_transport", "tcp", "-i", f"rtsp://mediamtx:8554/cam_{ch}_main"]
        )
        if target not in relays or relays[target].poll() is not None:
            relays[target] = subprocess.Popen(
                cmd
                + [
                    "-t",
                    "90" if demo else "600",
                    "-c:v",
                    "copy",
                    "-an",
                    "-rtsp_transport",
                    "tcp",
                    "-f",
                    "rtsp",
                    target,
                ],
                stderr=subprocess.DEVNULL,
            )


def portrait_bounds(frame):
    """Locate symmetric black padding around an upright phone recording."""
    h, w = frame.shape[:2]
    if w < h * 0.75:
        return (0, w)
    if not hasattr(frame, "ndim") or w < h:
        return None
    import numpy as np
    sample = frame[::12]
    if sample[:, :w//6].mean() > 4 or sample[:, -w//6:].mean() > 4:
        return None
    cols = np.flatnonzero(sample.mean(axis=(0, 2)) > 10)
    if not len(cols):
        return None
    left, right = int(cols[0]), int(cols[-1]) + 1
    if 0.3*h < right-left < 0.75*h and abs(w-right-left) < 0.03*w:
        return left, right
    return None


def infer_boxes(frame, bounds=None, road_candidates=None):
    h, w = frame.shape[:2]
    left, right = bounds or (0, w)

    def predict(top, bottom, threshold, people_only=False):
        image = frame[top:bottom, left:right] if bounds else frame
        result = model.predict(image, device=INFER_DEVICE, conf=threshold,
                               classes=[0] if people_only else None, verbose=False)[0]
        for x1, y1, x2, y2, conf, cls in result.boxes.data.cpu().tolist():
            yield dict(x1=(left+x1)/w, y1=(top+y1)/h, x2=(left+x2)/w, y2=(top+y2)/h,
                       label=result.names[int(cls)].lower(), conf=round(conf, 4), alert=False)

    # Keep weak observations separate from ordinary vehicle and crowd counts.
    boxes = []
    for d in predict(0, h, min(confidence, .20) if road_candidates is not None else confidence):
        if road_candidates is not None and d["label"] in {"car", "truck", "bus", "person", "bicycle"}:
            road_candidates.append(d)
        if d["conf"] >= confidence:
            boxes.append(d)
    if not bounds:
        return boxes
    # Overlapping tiles restore detail for small, partly hidden people. Assign
    # each center to one half and suppress duplicate full-frame/tile detections.
    split, margin = h//2, h//12
    people = [d for d in boxes if d["label"] == "person"]
    for top, bottom in ((0, split+margin), (split-margin, h)):
        for d in predict(top, bottom, crowd_confidence, True):
            if ((d["y1"]+d["y2"])*h/2 < split) != (top == 0):
                continue
            if (top and d["y1"]*h < top+2) or (bottom<h and d["y2"]*h > bottom-2):
                continue
            box = (d["x1"],d["y1"],d["x2"],d["y2"])
            if any(compute_iou(box, (p["x1"],p["y1"],p["x2"],p["y2"])) > .4 for p in people):
                continue
            d["crowd_only"] = True
            people.append(d)
            boxes.append(d)
    return boxes


def ai_loop():
    global latency
    previous = {}
    counts = {ch: 0 for ch in ACTIVE_CAMS}
    start = time.monotonic()
    while not stop.is_set():
        tick = time.monotonic()
        for ch in ACTIVE_CAMS:
            with frame_locks[ch]:
                packet = latest_frames.pop(ch, None)
            if packet is None:
                continue
            frame, at, source, offset, observed = packet
            if source is None and time.monotonic() - observed > .55:
                continue
            try:
                before = time.monotonic()
                bounds = portrait_bounds(frame)
                road_candidates = []
                boxes = infer_boxes(frame, bounds, road_candidates)
                latency = round((time.monotonic() - before) * 1000, 1)
                counts[ch] += 1
                with inject_lock:
                    if source is not active_injections.get(ch):
                        continue
                    mode = cam_modes[ch]
                    # Do not carry motion from a muted stream into an armed alert.
                    identity = ("demo", source["injection_id"]) if source else ("live", mode)
                    if previous.get(ch) != identity:
                        trackers[ch] = Tracker()
                        crowds[ch] = CrowdTracker()
                    previous[ch] = identity
                    roi = rois.get(str(ch), (0, 0, 1, 1))
                    aspect = frame.shape[1] / frame.shape[0]
                    pairs, indices = trackers[ch].update(boxes, observed, roi, road_candidates, aspect)
                    vehicles = [boxes[i] for i in indices]
                    if not source and mode == "muted":
                        crowds[ch] = CrowdTracker()
                        group = []
                    else:
                        group = crowds[ch].update(boxes, observed, roi)
                    if source:
                        source["samples"] += 1
                        source["processed"] = offset
                        # Independent single-shot alerts for collisions and crowds.
                        if source["crowd_count"]:
                            group = []
                        elif group:
                            source["crowd_count"] = len(group)
                        if pairs and boxes[pairs[0][0]].get("cyclist_fall"):
                            source["cyclist_falls"] = [*source.get("cyclist_falls", []), round(offset, 2)]
                            source["triggered"] = True
                        elif source.get("collision_at") is not None:
                            pairs = []
                        elif pairs:
                            pairs = pairs[:1]
                            source["triggered"] = True
                            source["collision_at"] = round(offset, 2)
                            source["rollover"] = len(pairs[0]) == 1
                    elif mode == "muted":
                        pairs = []
                    for pair in pairs:
                        for i in pair:
                            boxes[i]["alert"] = True
                    latest_boxes[ch] = boxes
                    if group:
                        crowd_boxes = [dict(b, alert=i in group) for i, b in enumerate(boxes)]
                        latest_boxes[ch] = crowd_boxes
                for pair in pairs:
                    handle_accident(ch, at, frame, mode, source, boxes, vehicles, offset)
                if group:
                    handle_accident(ch, at, frame, mode, source, crowd_boxes, vehicles, offset, len(group))
            except Exception as exc:
                if source:
                    source["processed"] = offset
                print("Frame processing failed", ch, type(exc).__name__, flush=True)
                stop.wait(0.1)
        elapsed = time.monotonic() - start
        if elapsed >= 5:
            for ch in ACTIVE_CAMS:
                fps[ch] = round(counts[ch] / elapsed, 2)
                counts[ch] = 0
            start = time.monotonic()
        interval = 0.02 if active_injections else live_interval
        stop.wait(max(0, interval - time.monotonic() + tick))


def telemetry():
    now = time.time()
    cams = []
    for ch in ACTIVE_CAMS:
        at = last_live.get(ch)
        demo = ch in active_injections
        online = bool(at and now - at < 6 and not demo)
        cams.append(
            dict(
                camera_id=f"cam_{ch}",
                name=f"Camera {ch}",
                online=online,
                last_frame=(
                    datetime.fromtimestamp(at, timezone.utc).isoformat() if at else None
                ),
                fps=fps.get(ch, 0),
                reconnecting=not PREVIEW and not online and not demo,
                demo=demo,
            )
        )
    jobs = list(Path(OUTPUT_DIR).glob("*.json"))
    failed = 0
    for job in jobs:
        try:
            failed += int(json.loads(job.read_text())["attempt"] > 0)
        except (OSError, ValueError, KeyError):
            continue
    return dict(
        site_id=SITE_ID,
        cameras=cams,
        metrics=dict(
            inference_ms=latency,
            pending=len(jobs),
            failed=failed,
            cpu=psutil.cpu_percent(),
            ram=psutil.virtual_memory().percent,
            disk=psutil.disk_usage(OUTPUT_DIR).percent,
        ),
    )


def heartbeat():
    while not stop.is_set():
        data = telemetry()
        try:
            data["metrics"]["mediamtx"] = not PREVIEW and requests.get(
                "http://mediamtx:9997/v3/paths/list", timeout=2
            ).ok
        except requests.RequestException:
            data["metrics"]["mediamtx"] = False
        try:
            requests.post(
                NOC_WEBHOOK + "/api/heartbeat", headers=HEADERS, json=data, timeout=3
            ).raise_for_status()
        except requests.RequestException:
            print("Heartbeat unavailable", flush=True)
        stop.wait(5)


@asynccontextmanager
async def lifespan(app):
    if PREVIEW:
        import numpy as np
        model.predict(np.zeros((720, 1280, 3), dtype=np.uint8), device=INFER_DEVICE, verbose=False)
    for ch in ACTIVE_CAMS:
        threading.Thread(target=stream_reader, args=(ch,), daemon=True).start()
    threading.Thread(target=ai_loop, daemon=True).start()
    if NOC_WEBHOOK:
        for video in (False, True):
            threading.Thread(
                target=worker, args=(OUTPUT_DIR, NOC_WEBHOOK, stop, video), daemon=True
            ).start()
        threading.Thread(target=heartbeat, daemon=True).start()
    try:
        yield
    finally:
        stop.set()
        for proc in list(relays.values()):
            if proc.poll() is None:
                proc.terminate()


# --- FastAPI Demo Control API ---
app = FastAPI(lifespan=lifespan, title="Addsoft Edge AI Demo Controller")

app.get("/api/health")(telemetry)


class ModeUpdate(BaseModel):
    mode: str  # "muted" | "armed" | "test"


class InjectRequest(BaseModel):
    ch: int
    clip: str
    auto_arm: bool = True
    send_to_noc: bool = True


@app.get("/state")
def get_state():
    clips = sorted([os.path.basename(p) for p in glob.glob(f"{CLIPS_DIR}/*.mp4")])
    with inject_lock:
        injs = {str(k): v.copy() for k, v in active_injections.items()}
        results = demo_results.copy()
    return {
        "modes": {
            str(k): (
                "test" if v == "muted" and injs.get(str(k), {}).get("auto_arm") else v
            )
            for k, v in cam_modes.items()
        },
        "boxes": {str(k): v for k, v in latest_boxes.items()},
        "clips": clips,
        "injections": injs,
        "demo_results": results,
        "detector_started": DETECTOR_STARTED,
        "online": [
            ch
            for ch, at in last_live.copy().items()
            if time.time() - at < 6 and ch not in active_injections
        ],
        "device": INFER_DEVICE,
    }


@app.post("/mode/{ch}")
def set_camera_mode(ch: int, body: ModeUpdate):
    if ch not in cam_modes:
        raise HTTPException(status_code=404, detail="Camera not active")
    if body.mode not in ("muted", "armed", "test"):
        raise HTTPException(status_code=400, detail="Invalid mode")
    with inject_lock:
        cam_modes[ch] = body.mode
        if ch in active_injections:
            active_injections[ch]["auto_arm"] = False
    print(f"[CONTROL] CAM {ch} mode set to {body.mode.upper()}", flush=True)
    return {"ch": ch, "mode": body.mode}


@app.post("/mute-all")
def mute_all():
    with inject_lock:
        for ch, source in list(active_injections.items()):
            finish_demo(ch, source, "stopped")
        for ch in cam_modes:
            cam_modes[ch] = "muted"
    print("[CONTROL] GLOBAL KILL SWITCH: All cameras MUTED", flush=True)
    return {"status": "all_muted"}


@app.post("/clips/upload")
def upload_clip(file: UploadFile = File(...)):
    safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", file.filename or "clip.mp4")
    if not safe_name.lower().endswith(".mp4"):
        safe_name += ".mp4"
    safe_name = Path(safe_name).stem[:100] + ".mp4"
    raw_path = os.path.join(tempfile.gettempdir(), f"raw_{uuid.uuid4().hex}.mp4")

    with open(raw_path, "wb") as f:
        while chunk := file.file.read(1024**2):
            if f.tell() + len(chunk) > 250 * 1024**2:
                f.close()
                os.remove(raw_path)
                raise HTTPException(413, "Clip too large")
            f.write(chunk)

    return normalize_clip(raw_path, safe_name)


def normalize_clip(raw_path, safe_name, start=0, duration=0):
    out_path = Path(CLIPS_DIR) / safe_name
    if out_path.exists():
        out_path = out_path.with_name(f"{out_path.stem}_{uuid.uuid4().hex[:8]}.mp4")
    temp = out_path.with_name(f".{uuid.uuid4().hex}.part")
    cmd = [FFMPEG, "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", str(start)]
    cmd += ["-i", raw_path]
    if duration > 0:
        cmd += ["-t", str(duration)]
    cmd += [
        "-vf",
        "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=25",
        "-c:v",
        "libx264",
        "-profile:v",
        "baseline",
        "-level",
        "3.1",
        "-pix_fmt",
        "yuv420p",
        "-g",
        "25",
        "-keyint_min",
        "25",
        "-sc_threshold",
        "0",
        "-bf",
        "0",
        "-an",
        "-movflags", "+faststart", "-f", "mp4", str(temp),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=180)
        if res.returncode != 0 or not temp.exists() or temp.stat().st_size < 1024:
            raise HTTPException(422, "Could not decode the clip. Check the video and trim range.")
        temp.replace(out_path)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "Conversion timed out. Try a shorter clip.")
    finally:
        Path(raw_path).unlink(missing_ok=True)
        temp.unlink(missing_ok=True)
    return {"clip": out_path.name, "status": "normalized"}


@app.post("/inject")
def trigger_inject(req: InjectRequest):
    if req.ch not in cam_modes:
        raise HTTPException(status_code=404, detail="Camera not found")
    clip_path = f"{CLIPS_DIR}/{os.path.basename(req.clip)}"
    if not os.path.isfile(clip_path) or not clip_path.lower().endswith(".mp4"):
        raise HTTPException(status_code=404, detail="Clip file not found")

    with inject_lock:
        if req.ch in active_injections:
            raise HTTPException(
                status_code=409, detail="Injection already running on this camera"
            )
        inj_id = uuid.uuid4().hex
        demo_results.pop(req.ch, None)
        latest_boxes[req.ch] = []
        active_injections[req.ch] = {
            "auto_arm": req.auto_arm,
            "send_to_noc": req.send_to_noc,
            "position": None,
            "processed": None,
            "samples": 0,
            "injection_id": inj_id,
            "clip": os.path.basename(clip_path),
            "clip_path": clip_path,
            "triggered": False,
            "crowd_count": 0,
            "started_at": time.time(),
        }

    return {
        "status": "started",
        "ch": req.ch,
        "injection_id": inj_id,
        "mode": cam_modes[req.ch],
    }


class UrlClipRequest(BaseModel):
    url: str
    clip_name: str = ""
    start_sec: float = 0.0
    duration_sec: float = 15.0


@app.post("/clips/fetch-url")
def fetch_clip_from_url(req: UrlClipRequest):
    url = req.url.strip()
    if not url.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=400, detail="Enter a valid http:// or https:// URL"
        )

    base_name = req.clip_name.strip() or f"yt_crash_{uuid.uuid4().hex[:6]}"
    safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", base_name)
    if not safe_name.lower().endswith(".mp4"):
        safe_name += ".mp4"

    raw_path = os.path.join(tempfile.gettempdir(), f"dl_{uuid.uuid4().hex}.mp4")

    safe_name = Path(safe_name).stem[:100] + ".mp4"
    # Download best MP4/video up to 720p using yt-dlp
    formats = "bestvideo[height<=720][ext=mp4]/best[height<=720][ext=mp4]/best"
    if PREVIEW:
        from yt_dlp import YoutubeDL
        options = dict(
            format=formats, outtmpl=raw_path, quiet=True, noplaylist=True,
            nopart=True, max_filesize=250 * 1024**2, socket_timeout=15,
            retries=1, js_runtimes={"node": {}}, noprogress=True,
        )
        try:
            with YoutubeDL(options) as downloader:
                if downloader.download([url]) or not Path(raw_path).is_file():
                    raise ValueError("Download unavailable")
        except Exception as exc:
            Path(raw_path).unlink(missing_ok=True)
            print("Video download failed", type(exc).__name__, flush=True)
            raise HTTPException(422, "Unable to retrieve this link. Try a public video or upload a local MP4.") from None
        return normalize_clip(raw_path, safe_name, req.start_sec, req.duration_sec)
    dl_cmd = [
        "yt-dlp",
        "--ignore-config", "--no-part", "--max-filesize", "250M",
        "--no-playlist",
        "-f",
        formats,
        "-o",
        raw_path,
        url,
    ]
    try:
        dl_res = subprocess.run(dl_cmd, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        Path(raw_path).unlink(missing_ok=True)
        raise HTTPException(504, "Download timed out. Upload a local MP4 instead.")
    if dl_res.returncode != 0 or not os.path.exists(raw_path):
        Path(raw_path).unlink(missing_ok=True)
        raise HTTPException(422, "Could not download this link. Check video availability or upload the MP4 directly.")

    return normalize_clip(raw_path, safe_name, req.start_sec, req.duration_sec)


@app.get("/clips/file/{clip_name}")
def serve_clip_file(clip_name: str):
    safe = os.path.basename(clip_name)
    path = f"{CLIPS_DIR}/{safe}"
    if not os.path.isfile(path) or not path.lower().endswith(".mp4"):
        raise HTTPException(status_code=404, detail="Clip file not found")
    return FileResponse(path, media_type="video/mp4")


@app.delete("/clips/{clip_name}")
def delete_clip_file(clip_name: str):
    safe = os.path.basename(clip_name)
    path = f"{CLIPS_DIR}/{safe}"
    if not os.path.isfile(path) or not path.lower().endswith(".mp4"):
        raise HTTPException(status_code=404, detail="Clip file not found")
    os.remove(path)
    return {"status": "deleted", "clip": safe}


@app.post("/inject/stop/{ch}")
def stop_injection(ch: int):
    with inject_lock:
        inj = active_injections.get(ch)
        if inj:
            finish_demo(ch, inj, "stopped")
    if not inj:
        return {"status": "not_running", "ch": ch}
    print(f"[INJECT] Manually stopped injection on CAM {ch}", flush=True)
    return {"status": "stopped", "ch": ch}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="warning")
