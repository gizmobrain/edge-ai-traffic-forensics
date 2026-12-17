# Local verification · 17 December 2026

The checks below used the Windows workspace and its existing Python 3.13 libraries. The detector ran on CPU with OpenVINO. No deployment, camera connection, real dispatch or external notification was attempted.

## Results

| Check | Observation |
|---|---|
| `python test_reproduction.py` | Passed. One stationary vehicle remained one track across a short detection gap. |
| `python verify.py` | Passed. Includes API tests, incident transitions, tracking, crowd rules, retries, simulated alert routing and YAML parsing. The timeout in the retry test is intentional. |
| FFmpeg evidence round trip in `verify.py` | Passed. Retrieved and decoded 402 frames over 40.4 seconds from generated test video. |
| `python verify_clips.py .preview/7cMDyPnShmo-test.mp4` | Passed all four saved replays. See alert times below. |
| Dashboard JavaScript | Node parsed the inline scripts in both dashboards. Browser rendering and clicks were outside this check. |
| Running preview | HTTP 200 for both dashboards, both Swagger pages, both OpenAPI schemas, Edge state, NOC health and the incident list. |
| Dependency metadata | Existing local packages satisfied the direct preview and NOC requirements. A fresh installation was not tested. |
| Git exclusions | Private camera configuration, recordings, NOC evidence, preview artifacts and local Python environments are ignored. |

The running preview reported **Detector update pending**. HTTP checks describe the existing process. Offline replays used the updated source. Save temporary evidence before restarting as described in the [README](README.md#api-and-evidence).

## Development recordings

Times are measured from the start of the normalized recording. They indicate when the rule triggered, not the exact impact time or end-to-end delivery latency.

| Local fixture | Scenario | Alert time |
|---|---|---|
| `Screen_Recording_2026-12-17_112239.mp4` | SUV and auto-rickshaw | 3.84 s |
| `Screen_Recording_2026-12-16_172739.mp4` | Truck and trailer | 6.84 s |
| `Screen_Recording_2026-12-17_113627.mp4` | Dashcam and motorcycle | 13.32 s |
| `7cMDyPnShmo-test.mp4` | Two cyclist falls | 2.16 s and 12.72 s |

The first three recordings live under `recordings/preview_clips/`. The fourth is a normalized test copy in `.preview/`. These examples informed the rules. They cannot establish accuracy on new traffic.

## Deployment checks still needed

- Docker and Ansible were unavailable. The YAML parser checked structure only. Build both images and verify mounts, Caddy, Nginx, stream access and receiver connectivity in isolation.
- The local preview uses the OpenCV package installed with its inference stack. The separate Edge container requirements include `opencv-python-headless` and `lapx`, which were absent from this local runtime. Their installation belongs to the container build check.
- Confirm camera health, recording retention, alert latency, recovery after outages and actual processing throughput with approved lab sources. Follow the [staging checklist](DEMO.md#remaining-rehearsal-checklist).
- Validate accuracy on independent labeled footage with ordinary traffic, near misses and varied lighting. Measure false alerts per camera-hour as well as missed incidents.
