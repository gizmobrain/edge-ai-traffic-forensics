# U3C pre-change audit · a633705

> Historical baseline. Original line numbers refer to the audited revision. For current behavior and test coverage, see [README.md](README.md) and [VERIFICATION.md](VERIFICATION.md).

Static review of the two services, dashboards, routing, recording, build and deployment files. No infrastructure access or offensive testing. Existing flow uses 28 RTSP pairs, 25-minute main-stream recording, OpenVINO export and prediction, normalized overlays, drill clip normalization, FFmpeg relay, multipart JPEG, JSON history, optional notifications and two-second operator polling.

|Priority|Original location|Finding and change order|
|---|---|---|
|Critical|ai-detector/detector.py 60–82, docker-compose.yml 2|Wrong RTSP host blocks live input. Correct it and bound reads.|
|Critical|detector.py 140–155, 237–257, 360–380, noc/main.py 105–111|Forced drill trigger reaches normal notifications. Bind source to frame, isolate relay and suppress demo delivery to external channels. Avoid restoring armed state over mute.|
|High|detector.py 163–259|Stale frames, index-based identity, camera-wide cooldown and stop timing distort decisions. Track distinct frames and approaching pairs in ROI. Preserve vehicle annotations.|
|High|noc/main.py 31–42, 78–110, 125–170|Concurrent writes lose updates, partial reads silently reset storage, 200-row truncation, local naive timestamps, short IDs and broad deduplication. Serialize atomic writes, keep history, use IST and stable event IDs.|
|High|detector.py 142–155, noc/main.py 172–190|Delivery lost after timeout. Video has no incident link. Persist retries and link bounded media by event.|
|High|mediamtx.yml 21 onward, docker-compose.yml 22–30|Source settings are environment specific. Keep private configuration outside version control. Coordinate migration before recreation.|
|Medium|noc/index.html 216–276, demo-wall.html 184–246|Poll can interrupt triage. Initial camera count goes stale. Add lifecycle, sound, filters, metrics, map, CSV and heartbeat expiry.|
|Medium|noc/Caddyfile 19–36, ansible/deploy-noc.yml 10–16|Dashboard alias and proxy directory differ from brief. Keep aliases and verify mounts before rollout. NOC image and Compose absent.|
|Low|ai-detector/Dockerfile 5, requirements.txt 1–8|Runtime export and floating versions make builds variable. Test image and cache artifacts before demonstration.|

Risks include track swaps at occlusion, calibration drift, extra encoding load, clock skew, old clients without event keys and storage growth. Test isolated copies before rollout. No labeled footage in Git.
