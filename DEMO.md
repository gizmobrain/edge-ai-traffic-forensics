# U3C staging and verification guide

See [the original audit](AUDIT.md) for severity and baseline lines. This is a staging candidate. No production hosts, DNS, clocks, emergency systems or external messaging services were changed or contacted for tests.

## Local video preview

The preview always uses port 5005. Open [NOC](http://localhost:5005/) or [Edge](http://localhost:5005/edge). If the port is busy, a second launch exits without selecting another port.

Run from the repository root. This workstation already has the local test libraries. For a clean Python installation, install the NOC requirements and the extra video libraries first.

```powershell
python -m pip install -r requirements-preview.txt
python run.py
```

The first start needs YOLOv8n weights and time to export the OpenVINO model. Wait for application startup to complete. Use the Edge wall URL printed by this process. An older process on another port will still serve its old code. Choose **Analyze demo video**, select a file, click **Upload**, wait for **Ready**, then **Analyze video**. Alternatively use **Fetch URL** for a supported public link. Website restrictions can prevent downloads. Use a local MP4 if that happens.

The preview runs CPU inference and never connects to CCTV. Normalized clips stay under recordings/preview_clips until deleted. Incidents and evidence are temporary and isolated per process. The NOC link on the Edge page points to the correct local receiver. Stop with Ctrl+C.

## Changes and operation

* Crowd alerts use the bottom centers of YOLO person boxes inside the configured camera ROI. Six or more in a window spanning 25% of frame width and height for three consecutive analyzed frames trigger a HIGH priority crowd_alert with person_count. CROWD_SPAN and CROWD_FRAMES tune this per installation. This measures proximity in the image, not distance in meters or intent. The densest group per camera is evaluated. A persistent group alerts once until it clears for three samples or a separate area becomes the focus. A playback can report one crowd alert, one general collision or rollover, and multiple cyclist falls. Cyclist alerts use separate event IDs and a three-second cooldown per channel. Use ARMED for live NOC alerts.

* ai-detector/detector.py preserves YOLOv8n export and the Ultralytics OpenVINO path. CPU is the portable default. The optional compose.gpu.yml exposes DRI for separately validated GPU setups. Check the actual backend logs before claiming acceleration. First startup needs weights and export dependencies. Prewarm on staging.
* Readers reconnect with bounded OpenCV reads, drain live streams and retain one frame per camera. The inference loop consumes each sample once. Source identity is checked again after inference. Test mode stays local, armed live events go to NOC, and injected clips use a separate demo relay suffix and ID.
* On the Edge wall select **Analyze demo video**, upload an MP4, choose a spare channel and select **Analyze video**. The selected channel temporarily processes the recording instead of its CCTV feed. Other channels continue normally. The clip runs once through the same YOLOv8n, ROI and collision rules as live video. The wall shows the number of sampled frames and the result. Uploads do not retrain the model. A clip can finish with no alerts. Distinct cyclist falls can appear at separate timestamps in one run. Uncheck the DEMO alert box to keep results local. Use the separate NOC drill button for a guaranteed test incident.
* At clip end or **Stop demo**, the reader reconnects to CCTV and keeps the channel's live mode. Select **ARMED** for live NOC alerts, **MUTED** to suppress them or **TEST** for local testing. Verify live frame health before relying on the channel. All live detections require operator verification.
* The vehicle pair check compares a closing trajectory up to 0.65 seconds before apparent contact with braking or rebound up to 0.5 seconds afterward. COLLISION_IOU=.30 distinguishes deep from shallow overlap. Shallow contact needs stronger evidence. COLLISION_FRAMES=3 controls motorcycle persistence and sets a lower bound on pair observations, with a minimum of four for the trajectory check. VEHICLE_CONF=.45 and COOLDOWN_SECONDS=60 per track pair are defaults. CAMERA_ROIS accepts JSON such as {"4":[0.1,0.2,0.9,0.95]} with normalized left, top, right, bottom. Full frame is default. Approach and stop thresholds need per-scene calibration. Track loss can reset cooldown. Congestion, occlusion and perspective remain sources of error.
* delivery.py saves UUID jobs and annotated JPEGs in the recordings bind mount. One sender retries with exponential delays capped at 300 s. One capture worker uses MediaMTX main-stream playback and FFmpeg stream copy. PRE_SECONDS=10, POST_SECONDS=30, VIDEO_ENABLED=1. The 25-minute existing main-stream buffer covers delayed captures if streams are available. Preview evidence ends at the end of the available file. Outside preview, the capture worker can loop an injected clip to fill the requested interval. No synthetic pre-event history is claimed. Duration varies by keyframes. H.265 browser support varies. Low disk space, missing segments or FFmpeg errors can leave only a snapshot. Delivered local snapshots expire after SNAPSHOT_DAYS=7 while the sender runs. Keep a disk budget for pending jobs and archive NOC evidence manually. Oversized clips can remain pending.
* noc/main.py keeps JSON records and old fields, serializes access in one process and replaces files atomically. Run exactly one worker. Legacy epoch values determine display time. Old history with no offset is preserved. New timestamps use Asia/Kolkata with ISO offsets. Response seconds use event to acknowledgement and include network delay. Demo and live identifiers are scoped separately. Only explicit opt-in enables external notifications for live events. All dispatch actions only write history.
* noc/index.html subscribes to server-sent events and polls every two seconds, labels modes, keeps open reviews in place, supports sound after user activation, local filters, CSV of all rows, camera telemetry and evidence playback. Metrics include both modes. Camera positions need CAMERA_LOCATIONS JSON keyed by site/camera, for example {"CTC_OFFICE_01/cam_4":{"latitude":20.0,"longitude":85.0}}. Example numbers are illustrative. Use surveyed values only. The offline grid shows configured positions. Site coordinates are regional references. No crash coordinates are inferred. demo-wall.html refreshes stream membership and gets live counts from the detector.
* Dockerfiles and requirements add psutil, NOC timezone data and the new modules. nginx.conf allows longer normalization requests. Caddy keeps the older dashboard alias and adds u3cnoc. The Ansible edge play checks private configuration before pulling. NOC proxy paths match the brief. The legacy NOC play only copies files and restarts containers. Install dependencies and confirm actual bind mounts before using it.
* The tracked mediamtx.yml is a template. Each Edge host must supply its own ignored mediamtx.private.yml. Historical commits remain unchanged. Rotate previously committed credentials through the infrastructure owner. Do not publish a diff containing old source lines. Ensure the Git mirror workflow is accounted for before pushing.

## Isolated staging only

1. Back up the current images, compose files, proxy files, private camera config, evidence including incidents_db.json and recordings. Before any checkout on another host, preserve that host's working MediaMTX config under mediamtx.private.yml outside version control. For staging use only approved lab sources. Confirm 28 main/sub pairs, recording paths and playback. Do not run the force-pull playbooks for a rehearsal.
2. Configure staging-only NOC_WEBHOOK and NOC_STREAM_URL in the edge .env. The former is the NOC base without /api, the latter ends in /live. Use lab addresses instead of the default internal addresses. Configure NOC_PUBLIC_HOST for WebRTC, the same optional EDGE_KEY on both services and a separate OPERATOR_KEY on NOC. Keys are optional for old clients. API clients send X-U3C-Key. Operators can use HTTP Basic with username operator through a trusted TLS proxy. The supplied HTTP routes require an isolated network. Access is shared per role, operator names are self-reported. Edge controls remain internal. Leave external notifications off.
3. Verify NTP on both Linux hosts with timedatectl show -p NTPSynchronized --value and compare date -u +%s and date -Is at the same instant. Investigate skew before measuring latency.
4. Use fresh lab directories only. The new NOC Compose file is a standalone receiver example. Existing NOC MediaMTX and host-network Caddy are separate prerequisites. Mount noc/index.html at /srv/noc-ui/index.html and check host ports 8095, 8889 and 9997. Verify the dashboard proxy /noc-api strips that prefix. Validate Caddy configuration before any approved reload.

```sh
docker compose -f noc/compose.yml config --quiet
docker compose -f noc/compose.yml up -d --build
docker compose -f noc/compose.yml ps
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail 50 ai-detector
docker stats --no-stream
```

## API reference

See /docs and /openapi.json on the receiver. In the preview, prefix receiver routes starting with /api/ with /noc-api. Edge routes already include /control. See the [preview walkthrough](README.md#api-and-evidence) for examples.

|Method and route|Contract|
|---|---|
|POST /api/accident-alert|Form site_id, camera_id, timestamp (epoch seconds), optional event_id, injection_id, is_simulated, metadata JSON and JPEG snapshot up to 5 MiB. Returns status and incident_id, plus live_url on creation. Reuse the same ID on retry. Legacy fallback uses exact timestamp.|
|POST /api/test-incident|Creates a local drill without media or external delivery.|
|GET /api/incident-stream|SSE feed of new incidents. Use the incident list to recover history after reconnecting.|
|GET /api/incidents and /api/incidents/{id}|Newest received first in incidents array, or a single record. Vehicle confidence is the highest observed ROI vehicle confidence. Uncalculated collision score stays null.|
|POST /api/incidents/{id}/triage|JSON action, operator, notes, dispatch_unit. Legacy escalate remains a simulated escalation. Invalid state returns 409.|
|PATCH /api/incidents/{id}/{action}|acknowledge, verify, resolve, close, reject. Same optional JSON fields. POST for dispatch.|
|POST /api/upload-evidence|Form site_id, camera_id, incident_id and MP4 video up to 128 MiB. Legacy uploads without incident_id are unlinked.|
|GET /api/evidence/{filename}|JPEG or MP4 by stored filename.|
|POST /api/heartbeat|Edge site_id, cameras array and metrics. Heartbeats expire after 16 s.|
|GET /api/cameras and /api/cameras/{id}/status|Last reported camera observations. Optional site_id on status. An injected feed pauses live observations.|
|GET /api/health and /api/system/status|NOC resource samples, previous API time and latest edge metrics. MediaMTX indicates API reachability. FPS is inference throughput. Pending includes video work. Failed counts jobs currently retrying.|
|GET /api/analytics and /api/reports|All-mode totals and downloadable CSV.|
|GET /control/api/health|Edge telemetry via NGINX. Existing control and playback routes retained.|
|POST /control/inject|JSON ch and clip. Optional send_to_noc defaults to true. Legacy auto_arm affects the display only. GET /control/state includes injections and the last demo_results per channel. POST /control/inject/stop/{ch} ends playback.|

## Tests and results

Run from repository root in an isolated Python environment.

```sh
python -m pip install -r requirements-preview.txt
python test_reproduction.py
python verify.py
```

See [verification results](VERIFICATION.md) for the latest checks and limits. The optional real-video tests require the separate local fixtures listed in [verify_clips.py](verify_clips.py).

## Remaining rehearsal checklist

- [ ] Confirm host clocks, DNS, private config, isolated destinations, free space, image builds, OpenVINO startup, actual FPS and stream playback. Leave all live cameras muted during drills.
- [ ] Open both walls. Enable sound. Create a drill and confirm one new alert, no outside notifications, operator notes, acknowledgement time, verify, simulated dispatch, resolution, closure. Reject a second drill. Check filters, CSV, configured camera marker and audit history.
- [ ] Play an ordinary single-vehicle clip and confirm no incident. Play an approved accident recording. Check the analysis result and, on a rule match, the demo label, annotated JPEG, simulated relay, deduplication per event and evidence. Confirm return to the original camera mode. Stop a second injection early and verify no stale live alert.
- [ ] Disconnect a lab source, observe last frame and offline state, restore it and check reconnection. Stop the staging receiver, inject, check pending and failure counts, restart the edge detector then receiver, and confirm one resulting incident and retained earlier records. Use docker compose restart ai-detector and docker compose -f noc/compose.yml restart noc-receiver on lab projects only.
- [ ] For unbiased evaluation use a separate receiver with external delivery off and a dedicated camera path fed by labeled recordings as ordinary RTSP input. Never route these to the production NOC. Replay normal traffic, congestion, traffic lights, overlap without contact, crashes and two independent events on one camera. Compare baseline and candidate on the same hardware, streams, durations and settings. Match each alert once to a labeled event within a predeclared time window. Log unmatched alerts per camera-hour, missed events, recall, median and p95 event-to-receipt delay, FPS, inference latency and docker stats CPU/RAM. Confirm 10 s before and 30 s after with known frame timestamps. Keep evaluation recordings separate from the development examples.
- [ ] Confirm access controls and evidence retention with the site owner. The JSON store and polling are intended for small demonstrations. Resource readings are OS samples and may differ from container quotas.

## Rollback

Stop the lab services without deleting volumes. Preserve new evidence and pending queue files separately. Restore the prior images, code, original private MediaMTX configuration at its previous mount, proxy configuration and matching database backup. Recreate the previous stack, verify stream readiness and incident history, and reconcile pending deliveries before enabling live alerts. Do not run both senders against the same directory.
