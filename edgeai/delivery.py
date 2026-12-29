"""Single sender. Commit jobs on disk before starting network I/O."""

import json
import os
import shutil
import subprocess
import time
from threading import Event
alert_ready = Event()
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
import requests

HEADERS = {"X-U3C-Key": os.getenv("EDGE_KEY", "")}
PRE = int(os.getenv("PRE_SECONDS", "10"))
POST = int(os.getenv("POST_SECONDS", "30"))
PREVIEW = os.getenv("U3C_PREVIEW") == "1"


def commit(path, job):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job))
    os.replace(tmp, path)


def enqueue(directory, data, jpeg, clip=None, offset=0):
    path = Path(directory) / (data["event_id"] + ".json")
    if jpeg:
        try:
            path.with_suffix(".jpg").write_bytes(jpeg)
        except OSError:
            path.with_suffix(".jpg").unlink(missing_ok=True)
    commit(path, dict(data=data, clip=clip, offset=offset, attempt=0, next=0))
    alert_ready.set()


def capture(job, path):
    data = job["data"]
    cmd = [os.getenv("FFMPEG", "ffmpeg"), "-nostdin", "-loglevel", "error", "-y"]
    if job["clip"]:
        if not PREVIEW:
            cmd += ["-stream_loop", "-1"]
        cmd += [
            "-ss",
            str(max(0, job["offset"] - PRE)),
            "-i",
            job["clip"],
        ]
    else:
        start = datetime.fromtimestamp(float(data["timestamp"]) - PRE, timezone.utc)
        query = urlencode(
            dict(
                path=data["camera_id"] + "_main",
                start=start.isoformat(),
                duration=PRE + POST,
                format="mp4",
            )
        )
        cmd += ["-i", "http://mediamtx:9996/get?" + query]
    tmp = path.with_suffix(".partial.mp4")
    cmd += [
        "-t",
        str(PRE + POST),
        "-an",
        "-c:v",
        "copy",
        "-movflags",
        "+faststart",
        str(tmp),
    ]
    try:
        subprocess.run(cmd, timeout=90, check=True, stderr=subprocess.DEVNULL)
        if tmp.stat().st_size < 1024:
            raise ValueError("Empty video")
        os.replace(tmp, path.with_suffix(".mp4"))
    finally:
        tmp.unlink(missing_ok=True)


def deliver(path, job, base):
    data = job["data"]
    if "incident_id" not in job:
        jpg = path.with_suffix(".jpg")
        files = (
            {"snapshot": (jpg.name, jpg.read_bytes(), "image/jpeg")}
            if jpg.exists()
            else None
        )
        res = requests.post(
            base + "/api/accident-alert",
            data=data,
            files=files,
            headers=HEADERS,
            timeout=8,
        )
        if files and res.status_code in (413, 415):
            res = requests.post(
                base + "/api/accident-alert", data=data, headers=HEADERS, timeout=8
            )
        res.raise_for_status()
        job.update(incident_id=res.json()["incident_id"], attempt=0, next=0)
        commit(path, job)
    if job.get("video"):
        with path.with_suffix(".mp4").open("rb") as video:
            fields = dict(
                site_id=data["site_id"],
                camera_id=data["camera_id"],
                incident_id=job["incident_id"],
            )
            res = requests.post(
                base + "/api/upload-evidence",
                data=fields,
                files={"video": video},
                headers=HEADERS,
                timeout=45,
            )
            res.raise_for_status()
            if res.json()["status"] != "archived":
                raise ValueError("Archive failed")
    elif not job.get("skip_video"):
        return
    path.unlink()
    path.with_suffix(".mp4").unlink(missing_ok=True)


def worker(directory, base, stop, video=False):
    folder = Path(directory)
    cleanup_at = 0
    while not stop.is_set():
        if video:
            if stop.wait(1):
                break
        else:
            alert_ready.wait(1)
            alert_ready.clear()
            if stop.is_set():
                break
        if not video and time.time() >= cleanup_at:
            cleanup_at = time.time() + 3600
            cutoff = time.time() - 86400 * int(os.getenv("SNAPSHOT_DAYS", "7"))
            for snap in folder.glob("*.jpg"):
                try:
                    if (
                        snap.stat().st_mtime < cutoff
                        and not snap.with_suffix(".json").exists()
                    ):
                        snap.unlink()
                except OSError:
                    continue
        for path in folder.glob("*.json"):
            if stop.is_set():
                return
            try:
                job = json.loads(path.read_text())
                if video:
                    if (
                        path.with_suffix(".ready").exists()
                        or job.get("video")
                        or job.get("skip_video")
                    ):
                        continue
                    age = time.time() - float(job["data"]["timestamp"])
                    if age < POST + 2 and not (PREVIEW and job["clip"]):
                        continue
                    disabled = (
                        os.getenv("VIDEO_ENABLED", "1") != "1"
                        or shutil.disk_usage(folder).free < 512 * 1024**2
                    )
                    if not disabled:
                        try:
                            capture(job, path)
                        except Exception as exc:
                            print(
                                "Video unavailable",
                                path.stem,
                                type(exc).__name__,
                                flush=True,
                            )
                            if age < POST + 75:
                                stop.wait(5)
                                continue
                            disabled = True
                    # Separate completion marker avoids racing the sender's JSON updates.
                    path.with_suffix(".ready").write_text("skip" if disabled else "ok")
                    continue
                if job["next"] > time.time():
                    continue
                ready = path.with_suffix(".ready")
                if ready.exists():
                    code = ready.read_text()
                    if code in ("ok", "skip"):
                        job.update(video=code == "ok", skip_video=code == "skip")
                if "incident_id" in job and not (
                    job.get("video") or job.get("skip_video")
                ):
                    continue
                try:
                    deliver(path, job, base)
                    if not path.exists():
                        ready.unlink(missing_ok=True)
                except Exception as exc:
                    job["attempt"] += 1
                    job["next"] = time.time() + min(300, 2 ** min(9, job["attempt"]))
                    commit(path, job)
                    print(
                        json.dumps(
                            dict(
                                event=path.stem,
                                error=type(exc).__name__,
                                retry=job["attempt"],
                            )
                        ),
                        flush=True,
                    )
            except (ValueError, OSError, KeyError) as exc:
                print("Queue error", type(exc).__name__, flush=True)
