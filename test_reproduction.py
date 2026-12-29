"""Small tracker regression test. No model, camera or third-party packages needed."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "ai-detector"))
from rules import Tracker


class TrackingTest(unittest.TestCase):
    def test_one_stationary_car_after_short_detection_gap(self):
        tracker = Tracker()
        car = dict(x1=.1, y1=.1, x2=.2, y2=.2, conf=.9, label="car")
        for t, boxes in [(0, [car]), (.12, []), (.24, [car])]:
            alerts, indices = tracker.update(boxes, t)
            self.assertEqual(alerts, [])
            self.assertEqual(indices, [0] if boxes else [])
        self.assertEqual(tracker.seq, 1)


if __name__ == "__main__":
    unittest.main()
