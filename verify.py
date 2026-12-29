"""Local tests only. No camera, relay, notification or external API calls."""

import os, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import Mock

from preview_runtime import ROOT, prepare_runtime

prepare_runtime()
sys.path.insert(0, str(ROOT / "ai-detector"))
from fastapi.testclient import TestClient

with tempfile.TemporaryDirectory() as tmp:
    os.environ.update(
        EVIDENCE_DIR=tmp, EDGE_KEY="", OPERATOR_KEY="", ENABLE_EXTERNAL_ALERTS="1"
    )
    from noc import main

    main.send_email_alert = Mock()
    main.send_telegram_alert = Mock()
    client = TestClient(main.app)

    def send(i):
        res = client.post(
            "/api/accident-alert",
            data=dict(
                site_id="test",
                camera_id="cam_4",
                timestamp=time.time(),
                event_id=str(i),
                is_simulated="true",
            ),
            files={"snapshot": ("test.jpg", b"\xff\xd8\xffstub", "image/jpeg")},
        )
        assert res.status_code == 200, res.text
        return res.json()["incident_id"]

    with ThreadPoolExecutor(5) as pool:
        ids = list(pool.map(send, list(range(8)) * 2))
    assert ids[:8] == ids[8:] and len(set(ids)) == 8
    base = "/api/incidents/" + ids[0]
    row = client.get(base).json()
    assert datetime.fromisoformat(row["timestamp"]).timestamp() == row["epoch"]
    assert row["timestamp"].endswith("+05:30")
    assert client.get("/api/evidence/" + row["snapshot"]).content.endswith(b"stub")
    assert client.post(
        "/api/upload-evidence",
        data=dict(site_id="test", camera_id="cam_4", incident_id=ids[0]),
        files={"video": ("x.mp4", b"0000ftypstub")},
    ).is_success
    assert client.get(base).json()["video"]
    assert client.post(base + "/dispatch").is_success
    assert client.get(base).json()["dispatch_simulated"] is True
    for step in ["acknowledge", "verify", "dispatch", "resolve", "close"]:
        assert client.request(
            "POST" if step == "dispatch" else "PATCH", base + "/" + step
        ).is_success
    assert client.post(base + "/dispatch").status_code == 409  # closed
    assert client.post("/api/test-incident").json()["incident"]["is_simulated"]
    assert len(client.get("/api/incidents").json()["incidents"]) == 9
    assert len(client.get("/api/reports").text.splitlines()) == 10
    for path in ["/docs", "/openapi.json", "/api/health", "/api/analytics"]:
        assert client.get(path).is_success
    assert client.post("/api/heartbeat", json={}).status_code == 422
    assert client.post(
        "/api/heartbeat",
        json={"site_id": "test", "cameras": [{"camera_id": "cam_4", "online": True}]},
    ).is_success
    assert client.get("/api/cameras/cam_4/status").json()["online"]
    from unittest.mock import patch

    with patch("noc.main.time.time", return_value=time.time() + 20):
        assert not client.get("/api/cameras/cam_4/status").json()["online"]
    assert (
        client.post("/api/accident-alert", data={"timestamp": "invalid"}).status_code
        == 422
    )
    assert client.post(
        "/api/incidents/" + ids[1] + "/triage", json={"action": "reject"}
    ).is_success
    crowd_form = dict(site_id="test", camera_id="cam_4", timestamp=time.time(),
                      injection_id="group-crowd", metadata='{"event_type":"crowd_alert","person_count":6}')
    result = client.post("/api/accident-alert", data=crowd_form).json()
    group = client.get("/api/incidents/" + result["incident_id"]).json()
    assert group["event_type"] == "crowd_alert" and group["person_count"] == 6
    assert group["is_simulated"] and group["priority"] == "HIGH"
    assert client.post("/api/accident-alert", data=crowd_form).json()["status"] == "duplicate_ignored"
    main.send_email_alert.assert_not_called()
    main.send_telegram_alert.assert_not_called()
    print("NOC API checks passed")

from rules import Tracker, CrowdTracker, compute_iou

crowds = CrowdTracker()
people = [dict(label="person", x1=.3+i*.035, x2=.33+i*.035, y2=.6) for i in range(7)]
spread = [dict(label="person", x1=i*.15,x2=i*.15+.04,y2=.5) for i in range(6)]
for i in range(6):
    assert not crowds.update(people[:5] if i<3 else spread, i*.25)
for i in range(3):
    assert not crowds.update(people, 2+i*.25, (0,0,.2,.2))
assert [len(crowds.update(people[:6],3+i*.25)) for i in range(6)] == [0,0,6,0,0,0]
for i in range(3):
    assert not crowds.update([],5+i*.25)
assert [len(crowds.update(people,6+i*.25)) for i in range(3)] == [0,0,7]
print("Crowd threshold, proximity, ROI, persistence and reset passed")
from delivery import enqueue, deliver
from pathlib import Path
from unittest.mock import patch
import json
import requests

for module in Path("ai-detector").glob("*.py"):
    compile(module.read_text(encoding="utf8"), str(module), "exec")


def car(x):
    return dict(x1=x, y1=0.2, x2=x + 0.2, y2=0.4, label="car")


def sequence(xs, roi=(0, 0, 1, 1)):
    tr = Tracker()
    found = []
    for i, x in enumerate(xs):
        boxes = [car(x), car(0.4)]
        if i % 2:
            boxes.reverse()
        found.extend(tr.update(boxes, 10 + i * 0.25, roi)[0])
    return len(found)


assert compute_iou((0, 0, 1, 1), (1, 1, 2, 2)) == 0
assert sequence([0.31] * 20) == 0
assert sequence([0.12, 0.15, 0.15, 0.15, 0.15]) == 0
assert sequence([0.28, 0.31, 0.34, 0.34, 0.34, 0.34, 0.34]) == 1
assert sequence([0.28, 0.31, 0.34, 0.34, 0.34], (0.8, 0, 1, 1)) == 0
assert sequence([0.31, 0.315, 0.32, 0.32, 0.32, 0.32]) == 0
print("Synthetic tracking checks passed")


def traffic(xs, step=.12, other=None, missing=None, gap=None, switch=False):
    tracker = Tracker()
    events = []
    for i, x in enumerate(xs):
        vehicle = car(x)
        if switch and i >= 2:
            vehicle["label"] = "truck"
        boxes = [car(other[i] if other else .4)]
        if i != missing:
            boxes.append(vehicle)
        if i % 2:
            boxes.reverse()
        events.extend(tracker.update(boxes, i*step + (1 if gap and i >= gap else 0))[0])
    return len(events)


# Edge contact, less than 10% IoU, then either a stop or a rebound.
assert traffic([.10, .16, .22, .22, .22, .22]) == 1
assert traffic([.10, .16, .22, .19, .16]) == 1
assert traffic([.10, .16, .22, .22, .22], switch=True) == 1
assert traffic([.10, .16, .22, .22, .22], missing=3) == 1
assert traffic([.10, .16, .22, .22, .22], gap=3) == 0
assert traffic([.10, .14, .18, .18, .18]) == 0  # stop short
assert traffic([.10, .16, .22, .28, .34, .40, .46, .52, .58]) == 0
assert traffic([.15, .17, .19, .21, .22, .22, .22]) == 0  # queue
assert traffic([.10,.16,.22,.22,.22], other=[.18,.24,.30,.30,.30]) == 0
for rate in (4, 6, 8, 12):
    assert traffic([.24 + min(i/rate, .5)*.20 for i in range(rate+1)], 1/rate) == 1
print("Brief impact, rebound, class change, dropped frame, outage, passing and queue checks passed")


def rider_sequence(heights, truck_right=0.7):
    tracker = Tracker()
    alerts = []
    for i, h in enumerate(heights):
        x = 0.45 + 0.02 * i
        boxes = [
            dict(label="truck", x1=0.1, y1=0.1, x2=truck_right, y2=0.78),
            dict(label="motorcycle", x1=x, y1=0.8-h, x2=x+0.2, y2=0.8),
        ]
        alerts.extend(tracker.update(boxes, i * 0.25)[0])
    return len(alerts)


assert rider_sequence([0.36, 0.36, 0.34, 0.24, 0.22]) == 1
assert rider_sequence([0.36] * 7) == 0
assert rider_sequence([0.36, 0.36, 0.34, 0.24, 0.22], truck_right=0.3) == 0
print("Motorcycle fall and passing checks passed")
from rules import side_impact, large_vehicle_impact, rider_impact


def rect(label, x, y, w, h):
    return dict(label=label, x1=x, y1=y, x2=x+w, y2=y+h)


auto = rect("car", .2, .3, .3, .4)
bike = rect("motorcycle", .49, .5, .1, .2)
away = rect("motorcycle", .53, .5, .1, .2)
history = [(0, [auto, away]), (.15, [auto, bike])]
assert side_impact(auto, away, history, .3)
assert not side_impact(auto, bike, history, .3)
bus = rect("bus", .3, .1, .45, .4)
rider = rect("person", .5, .4, .08, .3)
history = [(t, [bike, rect("bus", .35, .1, .35, h)]) for t, h in [(0, .2), (.1, .3)]]
assert large_vehicle_impact(bus, bike, [rider], history, .2)
assert not large_vehicle_impact(bus, bike, [], history, .2)
pov = rect("motorcycle", .2, .6, .6, .4)
history = [(0, [pov, rect("person", .47, .29, .06, .25)]),
           (.1, [pov, rect("person", .43, .25, .14, .42)])]
close = rect("person", .35, .15, .3, .7)
assert rider_impact(pov, close, history, .2)
assert not rider_impact(pov, close, [(0, [pov, close]), (.1, [pov, close])], .2)


def deflection(xs, moving=True, roi=(0, 0, 1, 1)):
    tracker = Tracker()
    events = []
    for i, x in enumerate(xs):
        step = max(0, i-3) if moving else 0
        vehicle = dict(rect("car", .42+.01*step, .4-.005*step, .08, .09), conf=.39)
        person = dict(rect("person", x-.01, .38, .02, .05), conf=.55 if i in (4, 5) else .28)
        boxes = [person] if person["conf"] >= .45 else []
        hits, _ = tracker.update(boxes, i*.2, roi, [vehicle, person])
        events.extend(hits)
    return events


swerve = [.49, .493, .496, .50, .51, .525, .54]
assert len(deflection(swerve)) == 1
assert not deflection(swerve, moving=False)
assert not deflection(swerve, roi=(0, 0, .3, .3))
assert not deflection([.46, .473, .486, .5, .513, .526, .54])
print("Road user deflection, stationary vehicle, ROI and steady crossing checks passed")


def pitch_sequence(ys, proportional=False, roi=(0, 0, 1, 1)):
    tracker = Tracker()
    events = []
    for i, y in enumerate(ys):
        h = [.15, .17, .21, .25, .3, .36, .4][i]
        w = .7*h if proportional else .1 + .007*i
        label = ["car", "truck", "bus"][i % 3]
        d = dict(rect(label, .5-w/2, y-h/2, w, h), conf=.3 if i == 4 else .7)
        boxes = [d] if d["conf"] > .45 else []
        hits, indices = tracker.update(boxes, .18*i, roi, [d], 16/9)
        for hit in hits:
            assert hit == (0,) and indices == [0]
        events.extend(hits)
    return events


pitch = [.35, .33, .35, .40, .47, .43, .40]
assert len(pitch_sequence(pitch)) == 1
assert not pitch_sequence(pitch, proportional=True)
assert not pitch_sequence([.35, .36, .38, .4, .44, .48, .52])
assert not pitch_sequence(pitch, roi=(0, 0, .25, .25))
print("Single-vehicle rollover, approach, no rebound and ROI checks passed")


def traffic_sequence(rows):
    tracker = Tracker()
    hits = []
    for i, row in enumerate(rows):
        boxes = [dict(d, conf=.8) for d in row]
        candidates = [d for d in boxes if d["label"] != "motorcycle"]
        alerts, _ = tracker.update(boxes, i*.12, road_candidates=candidates, aspect=16/9)
        hits.extend(alerts)
    return hits


hood = rect("car", 0, .67, .99, .3)
approach = [[hood, rect("person", .45-.006*i, .34-.02*i, .06+.013*i, .14+.04*i),
             rect("motorcycle", .45-.006*i, .4, .06+.013*i, .12+.03*i)]
            for i in range(10)]
assert not traffic_sequence(approach)
spread = rect("person", .30, .22, .385, .5)
assert traffic_sequence(approach + [[hood, spread]])
assert not traffic_sequence([row[:2] for row in approach] + [[hood, spread]])
assert not traffic_sequence([[rect("truck", .2, .2, .55, .4),
                              rect("truck", .78-.015*i, .36, .17, .24)]
                             for i in range(12)])

tracker = Tracker()
for t in (0, .12, .24, .36):
    tracker.update([auto] if t in (0, .36) else [], t)
assert tracker.seq == 1
for t in (.48, .60, .72, .84):
    tracker.update([], t)
tracker.update([auto], .96)
assert tracker.seq == 2
print("Dashcam approach, rider displacement, truck passing and tracking gaps passed")
with tempfile.TemporaryDirectory() as folder:
    enqueue(folder, dict(event_id="stable"), b"image")
    path = Path(folder) / "stable.json"
    with patch("delivery.requests.post", side_effect=requests.Timeout):
        try:
            deliver(path, json.loads(path.read_text()), "http://test")
        except requests.Timeout:
            pass
        else:
            raise AssertionError()
    job = json.loads(path.read_text())
    job["skip_video"] = True
    with patch("delivery.requests.post") as post:
        post.return_value.json.return_value = {"incident_id": "abc"}
        deliver(path, job, "http://test")
        assert post.call_args.kwargs["data"]["event_id"] == "stable"
    assert not path.exists()
    print("Queue replay check passed")

import yaml
import subprocess
import imageio_ffmpeg
from delivery import capture

for config in [
    "docker-compose.yml",
    "compose.gpu.yml",
    "noc/compose.yml",
    "mediamtx.yml",
    "ansible/deploy-edge.yml",
    "ansible/deploy-noc.yml",
]:
    parsed = yaml.safe_load(Path(config).read_text())
    assert parsed
    if config == "mediamtx.yml":
        assert len(parsed["paths"]) == 56
print("YAML parsing passed")

with tempfile.TemporaryDirectory() as folder:
    main.root = Path(folder)
    main.DB_FILE = str(main.root / "incidents_db.json")
    os.environ["FFMPEG"] = ff = imageio_ffmpeg.get_ffmpeg_exe()
    src = main.root / "test.mp4"
    subprocess.run(
        [
            ff,
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=10",
            "-t",
            "5",
            "-c:v",
            "libx264",
            "-g",
            "10",
            str(src),
        ],
        check=True,
    )
    capture(dict(data={}, clip=str(src), offset=1), main.root / "job.json")
    inc = send(91)
    with (main.root / "job.mp4").open("rb") as video:
        res = client.post(
            "/api/upload-evidence",
            data=dict(site_id="test", camera_id="cam_4", incident_id=inc),
            files={"video": video},
        )
        assert res.is_success
    name = client.get("/api/incidents/" + inc).json()["video"]
    playback = main.root / "received.mp4"
    playback.write_bytes(client.get("/api/evidence/" + name).content)
    frames, seconds = imageio_ffmpeg.count_frames_and_secs(str(playback))
    print("Video roundtrip", frames, seconds)
    assert 39 <= seconds <= 41

from delivery import worker
from threading import Event, Thread

with tempfile.TemporaryDirectory() as folder:
    enqueue(folder, dict(event_id="auto"), None)
    Path(folder, "auto.ready").write_text("skip")
    done = Event()
    result = Mock()
    result.json.return_value = {"incident_id": "autotest"}
    with patch(
        "delivery.requests.post", side_effect=[requests.Timeout, result]
    ) as post:
        thread = Thread(target=worker, args=(folder, "http://test", done), daemon=True)
        thread.start()
        try:
            for _ in range(70):
                if not Path(folder, "auto.json").exists():
                    break
                time.sleep(0.1)
            assert post.call_count == 2 and not Path(folder, "auto.json").exists()
        finally:
            done.set()
            thread.join(2)
print("Automatic worker retry passed")

# Exercise the actual reader and inference loop without opening any camera or
# downloading model weights. Only the input frames and YOLO predictions are fake.
from types import SimpleNamespace

with patch.dict(sys.modules, {"cv2": Mock(), "ultralytics": Mock(), "uvicorn": Mock()}), patch(
    "os.makedirs"
):
    import detector as edge

from unittest.mock import MagicMock
portrait = MagicMock(shape=(720, 1280, 3))
def detections(*rows):
    result = Mock(names={0: "person"})
    result.boxes.data.cpu.return_value.tolist.return_value = rows
    return [result]

duplicate = [20, 100, 40, 160, .8, 0]
with patch.object(edge.model, "predict", side_effect=[
    detections(duplicate), detections(duplicate), detections([60, 120, 90, 180, .3, 0])
]):
    found = edge.infer_boxes(portrait, (440, 840))
    assert len(found) == 2 and found[1]["crowd_only"]
    assert found[1]["x1"] == 500/1280 and found[1]["y1"] == 420/720

with tempfile.TemporaryDirectory() as folder:
    edge.CLIPS_DIR = edge.OUTPUT_DIR = folder
    edge.NOC_STREAM_URL = ""
    edge.NOC_WEBHOOK = "http://test"
    edge.ACTIVE_CAMS = [4]
    edge.cam_modes[4] = "armed"
    edge.enqueue = Mock()
    edge.cv2.imencode.return_value = (True, Mock())
    edge.draw_boxes_on_frame = Mock()
    Path(folder, "traffic.mp4").touch()
    request = edge.InjectRequest(ch=4, clip="traffic.mp4")
    frame = SimpleNamespace(shape=(100, 100, 3))

    def analyze(source, positions, pedestrians=False):
        # Control the time of each observation, independent of test machine load.
        remaining = iter(enumerate(positions))
        edge.stop = Event()

        def next_sample(_):
            sample = next(remaining, None)
            if sample is None:
                edge.stop.set()
                return
            i, xs = sample
            offset = i / 4
            age = 5 if source else 2
            observed = offset if source else time.monotonic() + offset
            edge.latest_frames[4] = (frame, time.time() - age + offset, source, offset, observed)
            prediction = Mock()
            prediction.names = {2: "person" if pedestrians else "car"}
            prediction.boxes.data.cpu.return_value.tolist.return_value = [
                [x, 20, x + 20, 40, 0.9, 2] for x in xs
            ]
            edge.model.predict.return_value = [prediction]

        edge.stop.wait = next_sample
        next_sample(0)
        edge.ai_loop()

    edge.trigger_inject(request)
    source = edge.active_injections[4]
    source["started_at"] -= 10
    analyze(source, [[30]] * 8)
    edge.enqueue.assert_not_called()
    assert not source["triggered"] and source["samples"] == 8
    edge.stop_injection(4)
    edge.trigger_inject(request)
    source = edge.active_injections[4]
    collision = [[x, 40] for x in (28, 31, 34, 34, 34, 34)]
    analyze(source, collision)
    assert source["triggered"] and edge.enqueue.call_count == 1
    assert edge.enqueue.call_args.args[1]["is_simulated"] == "true"
    assert edge.enqueue.call_args.args[1]["injection_id"] == source["injection_id"]

    # Simulate the last clip frame followed by EOF. The next open must use RTSP.
    edge.stop = Event()
    clip = Mock()
    clip.get.return_value = 25
    clip.read.side_effect = [(True, frame), (False, None)]
    source["position"] = source["processed"] = 0
    def open_video(path, *_):
        if path == source["clip_path"]:
            return clip
        edge.stop.set()
        return Mock()

    edge.cv2.VideoCapture.side_effect = open_video
    edge.stream_reader(4)
    assert edge.cv2.VideoCapture.call_args.args[0] == "rtsp://mediamtx:8554/cam_4_sub"
    assert edge.demo_results[4]["status"] == "complete"
    assert edge.cam_modes[4] == "armed" and 4 not in edge.active_injections
    analyze(None, collision)
    assert edge.enqueue.call_count == 2
    assert edge.enqueue.call_args.args[1]["is_simulated"] == "false"
    edge.cam_modes[4] = "muted"
    analyze(None, collision)
    assert edge.enqueue.call_count == 2
    print("Demo and CCTV routing checks passed with synthetic predictions")
    group_frames = [[20,24,28,32,36,40]]*6
    analyze(None, group_frames, pedestrians=True)
    assert edge.enqueue.call_count == 2  # muted
    edge.cam_modes[4] = "armed"
    analyze(None, group_frames, pedestrians=True)
    assert edge.enqueue.call_count == 3
    alert = edge.enqueue.call_args.args[1]
    assert alert["is_simulated"] == "false"
    assert json.loads(alert["metadata"])["person_count"] == 6
    edge.trigger_inject(request)
    source = edge.active_injections[4]
    analyze(source, group_frames, pedestrians=True)
    assert edge.enqueue.call_count == 4
    alert = edge.enqueue.call_args.args[1]
    assert alert["is_simulated"] == "true"
    assert alert["injection_id"] != source["injection_id"]
    assert json.loads(alert["metadata"])["event_type"] == "crowd_alert"
    print("Crowd alert routing passed for muted, armed and demo modes")

    edge.stop_injection(4)
    edge.trigger_inject(request)
    source = edge.active_injections[4]
    edge.enqueue.reset_mock()
    riding = [[42, 45, 54, 75, .85, 1], [44, 21, 52, 56, .8, 0]]
    flat = [[36, 62, 62, 74, .75, 1]]
    fallen = [[30, 58, 66, 91, .85, 0]]
    def cycle_predictions(rows):
        result = Mock(names={0: "person", 1: "bicycle"})
        result.boxes.data.cpu.return_value.tolist.return_value = rows
        return [result]

    def cycle_sequence(rows):
        with patch.object(edge.model, "predict", side_effect=list(map(cycle_predictions, rows))):
            analyze(source, [[] for _ in rows])

    cycle_sequence([riding]*12 + [riding[:1]]*8 + [[]]*8 + [flat]*6)
    edge.enqueue.assert_not_called()
    cycle_sequence([riding]*5 + [fallen]*2 + [[]]*10 + [riding]*5 + [flat]*2)
    events = [call.args[1] for call in edge.enqueue.call_args_list]
    assert len(events) == len({e["injection_id"] for e in events}) == 2
    assert all(json.loads(e["metadata"])["cyclist_fall"] for e in events)
    edge.stop_injection(4)
    assert edge.demo_results[4]["cyclist_falls"] == [1.5, 5.75]
    assert not edge.demo_results[4]["rollover"]
    print("Upright cycling, parked bike, rider separation and two distinct fall alerts passed")
