# Addsoft U3C Traffic Forensics

U3C analyzes traffic video at the Edge and sends suspected incidents to a central Network Operations Centre (NOC). Operators review a snapshot, video and incident history before deciding how to respond. Dispatch is simulated.

**Start here:** [Local setup](#local-setup) · [Run a demo](#run-a-demo) · [API and evidence](#api-and-evidence) · [Verification](#verification) · [Deployment guide](DEMO.md)

## How it works...

1. The Edge service reads a saved clip or, in a deployed installation, an RTSP feed from MediaMTX.
2. YOLOv8n runs through OpenVINO to detect people and vehicles. Per-camera rules follow motion across frames to flag possible impacts, rollovers, motorcycle or bicycle falls and crowds.
3. The Edge queues the event on disk. It sends the alert and available JPEG snapshot to the NOC first. A separate worker uploads the MP4 when ready. Failed jobs retry while the queue exists.
4. The NOC stores the incident, sends a server-sent event (SSE) to connected dashboards and serves the evidence. The dashboard also polls every two seconds.
5. An operator reviews the evidence, records notes and updates the status. A detection is a prompt for review. The vehicle confidence is an object detection score, not the probability of an accident.

| | Local preview | Deployed services |
|---|---|---|
| Video input | Saved clips on eight camera slots, physical cameras disconnected | RTSP feeds and injected recordings, 28 configured camera channels |
| Runtime | Edge and NOC together on port 5005 | Edge Compose stack and separate NOC receiver |
| Storage | Uploaded clips survive restart. NOC incidents, evidence and queued jobs are temporary. | Bind-mounted recordings and NOC evidence, including `incidents_db.json` |
| Alerts | Simulations only, external messaging disabled | Armed live channels can send to the NOC. External messaging requires separate configuration. |

## Local setup

Use a terminal in the repository root. On a clean Windows installation with Python 3.11 or newer, create an isolated environment. These commands use the virtual environment directly, so PowerShell activation is optional.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-preview.txt
.\.venv\Scripts\python.exe run.py
```

On an already configured machine, use the Python interpreter that has the dependencies. If `python` is unavailable, use its full path. This workstation also has a local `.testdeps` setup that [preview_runtime.py](preview_runtime.py) can select outside a virtual environment. Do not copy compiled packages between Python versions.

```powershell
python run.py --status
python run.py
```

On the original Windows workstation, this command checks the preview when Python is missing from PATH. It relies on the existing local libraries. Replace `run.py --status` with `run.py` to launch or `verify.py` to run checks.

```powershell
& 'C:\Program Files\LibreOffice\program\python.exe' -B run.py --status
```

The first run needs local YOLO weights or access to download them and time to export the OpenVINO model. Wait for startup to complete. Keep the terminal open. Starting a second copy checks the existing preview and leaves it running.

| Open in a browser | What to check |
|---|---|
| [Edge dashboard](http://localhost:5005/edge) | Uploads, camera slots, analysis and results |
| [NOC dashboard](http://localhost:5005/) | Incident review, evidence, camera health and reports |
| [Edge Swagger UI](http://localhost:5005/control/docs) | Video and camera control endpoints |
| [NOC Swagger UI](http://localhost:5005/noc-api/docs) | Incident, evidence and monitoring endpoints |
| [NOC health](http://localhost:5005/noc-api/api/health) | Receiver status and recent Edge metrics |

**Office access.** The preview listens on all interfaces without authentication. Only use it on a trusted network. Anyone with access can view evidence, change incidents, run analysis and delete clips. For a colleague on an allowed network, replace `localhost` with the host's current LAN address printed at startup. Keep port 5005 and the same path. Do not publish the preview to the internet.

## Run a demo

1. Open both dashboards. On the NOC page, optionally enable sound.
2. On the Edge page, click **Analyze demo video**. Select an MP4 and click **Upload**, or paste a supported public link and click **Fetch URL**. Check the start and duration for URL imports. If the site blocks retrieval, use an authorized local copy.
3. Wait for **Ready**. Choose a camera slot and the saved clip. Leave **Send DEMO alerts** checked for NOC delivery, or clear it for local analysis only.
4. Click **Analyze video**. The clip plays once. The player may slow down while CPU inference catches up. **Stop demo** ends the injection early.
5. Review the result on the Edge wall. Injection alone does not create an incident. When an alert arrives, review the NOC snapshot and wait for video evidence if needed.
6. A typical workflow is **Acknowledge → Verify → Simulate dispatch → Mark Resolved → Close**. Use **Reject** for a false alarm. Rejected and closed incidents are final. Use **Minimize** to leave the review open for later.

For a guaranteed practice incident, choose **Test NOC Alert** in the NOC. For a manual video drill, choose a recording, pause at the desired frame and click **Capture frame & video**. Manual drills bypass AI detection.

**Delete a saved clip.** Stop playback and let pending evidence uploads finish. Under **Normalized Crash Clip**, select the filename, click **Delete Clip** and confirm. This permanently removes that saved source. The NOC manages its own evidence files separately.

### What the detector checks

- FFmpeg normalizes clips to 1280 × 720 H.264 at 25 FPS. The detector samples every third frame, about 8.3 samples per second of source video. Live input uses the latest available frame and targets six analysis cycles per second by default.
- Vehicle rules compare approach, overlap, braking, changes of direction, tilt and rider displacement. The general tracker can bridge short gaps with a strong spatial match. Long gaps or source changes reset motion history.
- Bicycle tracking considers rider posture, separation and repeated observations of a toppled bike. A clip can report distinct cyclist falls, one other suspected collision or rollover, and one crowd alert.
- Crowd detection defaults to at least six people clustered within 25% of the frame width and height for three consecutive analyzed frames. Tall portrait clips get extra person detection passes.
- Camera movement, occlusion, lighting and unfamiliar vehicles can cause misses or false alerts. Distances are measured in image coordinates. The system does not establish fault, injury severity or calibrated road speed.

## API and evidence

Use these paths on the preview host. The Swagger pages show request schemas and let you execute real operations on that instance.

| Method | Path | Purpose |
|---|---|---|
| GET | `/control/state` | Available clips, camera modes, active injections and demo results |
| POST | `/control/clips/upload` or `/control/clips/fetch-url` | Prepare a local file or URL |
| POST | `/control/inject` | Start analysis using a saved clip name |
| POST | `/control/inject/stop/{ch}` | Stop an injection |
| DELETE | `/control/clips/{clip_name}` | Delete a saved source MP4 |
| GET | `/noc-api/api/incident-stream` | Subscribe to new incidents via SSE |
| GET | `/noc-api/api/incidents` | Read incident records, newest first |
| GET | `/noc-api/api/incidents/{inc_id}` | Read one incident |
| GET | `/noc-api/api/evidence/{filename}` | Retrieve the stored JPEG or MP4 |
| POST | `/noc-api/api/incidents/{inc_id}/triage` | Update status, operator and notes |
| GET | `/noc-api/api/reports` | Download the incident CSV |

Example request body for `POST /control/inject`. Replace the filename with an entry from `clips` in [Edge state](http://localhost:5005/control/state).

```json
{"ch": 4, "clip": "example.mp4", "send_to_noc": true}
```

**Find evidence.** Open [incidents](http://localhost:5005/noc-api/api/incidents), locate the incident ID, and copy its exact `snapshot` or `video` value into the Swagger evidence endpoint's `filename` field. The ID and original upload name are different identifiers. An empty video field can mean capture is pending or unavailable. The default capture requests 10 seconds before and 30 seconds after the event. A short preview clip may provide less footage.

**Before restarting**, download any evidence you need and export the incident CSV. The CSV does not include media. To save the available files for one incident in PowerShell, use a new backup directory outside the repository:

```powershell
$api = 'http://localhost:5005/noc-api/api'
$id = Read-Host 'Incident ID'
$incident = Invoke-RestMethod "$api/incidents/$id"
$folder = New-Item -ItemType Directory -Path (Join-Path $HOME ("U3C-" + $incident.id + "-" + (Get-Date -Format yyyyMMdd-HHmmss)))
$incident | ConvertTo-Json -Depth 10 | Set-Content (Join-Path $folder.FullName 'incident.json') -Encoding UTF8
foreach ($name in @($incident.snapshot, $incident.video)) {
    if ($name -and $name -eq [IO.Path]::GetFileName($name)) {
        Invoke-WebRequest "$api/evidence/$name" -OutFile (Join-Path $folder.FullName $name)
    }
}
```

Check the saved files before stopping the server. Press **Ctrl+C** in the launching terminal and run `python run.py` again to load changed Python code. Refresh browser-only edits with **Ctrl+F5**.

## Project map

| Path | Responsibility |
|---|---|
| [run.py](run.py), [preview.py](preview.py), [preview_runtime.py](preview_runtime.py) | Startup, preview routes and local interpreter selection |
| [demo-wall.html](demo-wall.html) | Edge controls, playback and overlays |
| [ai-detector/detector.py](ai-detector/detector.py) | Video readers, inference, injection and Edge API |
| [ai-detector/rules.py](ai-detector/rules.py) | Motion, bicycle and crowd tracking |
| [ai-detector/delivery.py](ai-detector/delivery.py) | Queued alerts, retries and video capture |
| [noc/main.py](noc/main.py), [noc/index.html](noc/index.html) | Receiver API, storage and operator dashboard |
| [docker-compose.yml](docker-compose.yml), [nginx.conf](nginx.conf), [mediamtx.yml](mediamtx.yml) | Edge services, proxy and public camera template |
| [noc/compose.yml](noc/compose.yml), [noc/Caddyfile](noc/Caddyfile) | Receiver container and proxy example |
| [ansible/](ansible/) | Deployment playbooks and inventory. Review host paths and mounts before use. |
| [DEMO.md](DEMO.md), [AUDIT.md](AUDIT.md) | Staging procedure and historical pre-change findings |

Keep `recordings/`, `noc/evidence/`, `.preview/`, `.testdeps/`, `.venv/`, model weights, exported models, `.env` and `mediamtx.private.yml` local. They may contain private footage, credentials or machine-specific dependencies. The public camera template is separate from the private file mounted by Compose.

## Verification

Run from the repository root with the configured Python interpreter. Use `.\.venv\Scripts\python.exe` in place of `python` if needed.

```powershell
python test_reproduction.py
python verify.py
python verify_clips.py
python verify_clips.py .preview/7cMDyPnShmo-test.mp4
```

- [test_reproduction.py](test_reproduction.py) is a standard-library smoke test for tracking across a short gap.
- [verify.py](verify.py) exercises the API, simulated routing, motion rules, video transfer, retry behavior and YAML parsing. It uses temporary records, mocked notifications and synthetic predictions.
- [verify_clips.py](verify_clips.py) runs OpenVINO on three specific local MP4s in `recordings/preview_clips/`. Their names are listed in the script. The optional argument adds the normalized two-fall bicycle clip. These recordings are excluded from Git. Skip video replays if the fixtures are unavailable.

See [verification results](VERIFICATION.md) for the last local run and its limits. For isolated deployment, configuration, camera checks and rollback, follow [DEMO.md](DEMO.md).

## Troubleshooting

| Symptom | What to check |
|---|---|
| Port 5005 occupied | Run `python run.py --status`. The launcher does not switch to a different port. |
| Detector update pending | Save temporary evidence before restarting the original process. |
| No NOC incident | Check the Edge result, **Send DEMO alerts**, and the NOC health endpoint. For live delivery, verify the channel is armed. |
| Cameras offline in preview | Physical CCTV is disconnected by design. A heartbeat confirms service connectivity only. |
| HTTP 409 during triage | Refresh the incident. Closed and rejected records cannot be changed. |
| HTTP 404 for evidence | Verify the stored filename and confirm the preview session still exists. |
