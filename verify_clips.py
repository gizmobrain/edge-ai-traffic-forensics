"""Offline OpenVINO regression check for locally saved demo uploads."""
import os
import sys
import tempfile

from preview_runtime import ROOT, prepare_runtime


def check(edge, path, start, end, *, cycling=False):
    cap = edge.cv2.VideoCapture(str(path))
    tracker = edge.Tracker()
    hits = []
    frames = 0
    try:
        fps = cap.get(edge.cv2.CAP_PROP_FPS)
        if not cap.isOpened() or fps <= 0:
            raise RuntimeError(f"Cannot read {path}")
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            timestamp = frames / fps
            frames += 1
            if (frames - 1) % 3:
                continue
            candidates = []
            boxes = edge.infer_boxes(frame, edge.portrait_bounds(frame), candidates)
            alerts, _ = tracker.update(boxes, timestamp, road_candidates=candidates,
                                       aspect=frame.shape[1] / frame.shape[0])
            if alerts:
                if cycling and not boxes[alerts[0][0]].get("cyclist_fall"):
                    raise AssertionError("Unexpected non-cyclist alert")
                hits.append(timestamp)
    finally:
        cap.release()
    print(path.name, frames, "frames, alerts at", hits, flush=True)
    # The first alert is the one shown by the demo. Reject premature alerts.
    if not hits or not start <= hits[0] <= end:
        raise AssertionError(f"Expected first alert between {start} and {end} seconds")
    if cycling and (len(hits) != 2 or not 11 <= hits[1] <= 13.5):
        raise AssertionError("Expected two separate cyclist falls")


if __name__ == "__main__":
    prepare_runtime()
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / "ai-detector"))
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(U3C_PREVIEW="1", EVIDENCE_DIR=folder, NOC_WEBHOOK="",
                          NOC_STREAM_URL="", YOLO_AUTOINSTALL="false", INFER_DEVICE="cpu",
                          YOLO_CONFIG_DIR=folder)
        import detector

        # Optional normalized copy of the two-fall Short, kept outside version control.
        if len(sys.argv) > 1:
            from pathlib import Path
            check(detector, Path(sys.argv[1]), 1.8, 3, cycling=True)
        for name, start, end in [
            ("2026-12-17_112239", 3.3, 5.0),
            ("2026-12-16_172739", 6.0, 8.5),
            ("2026-12-17_113627", 12.9, 14.5),
        ]:
            check(detector, ROOT / detector.CLIPS_DIR / f"Screen_Recording_{name}.mp4", start, end)
