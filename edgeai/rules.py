"""Per-camera tracking and time-based motion checks in image coordinates."""

import math
import os
from itertools import combinations

IOU = float(os.getenv("COLLISION_IOU", ".30"))
STREAK = max(1, int(os.getenv("COLLISION_FRAMES", "3")))
COOLDOWN = float(os.getenv("COOLDOWN_SECONDS", "60"))


class CrowdTracker:
    """Find the densest small rectangle of pedestrian ground points in one camera."""

    def __init__(self):
        self.span = min(1.0, max(0.01, float(os.getenv("CROWD_SPAN", "0.25"))))
        self.frames = max(1, int(os.getenv("CROWD_FRAMES", "3")))
        self.last = None
        self.count = 0
        self.center = None
        self.sent = False
        self.missing = 0

    def update(self, boxes, now, roi=(0, 0, 1, 1)):
        points = []
        for i, box in enumerate(boxes):
            if box["label"] != "person" or box.get("impact_only"):
                continue
            x, y = (box["x1"] + box["x2"]) / 2, box["y2"]
            if roi[0] <= x <= roi[2] and roi[1] <= y <= roi[3]:
                points.append((y, x, i))
        points.sort()
        best = []
        if len(points) >= 6:
            for left in {x for _, x, _ in points}:
                strip = [p for p in points if left <= p[1] <= left + self.span]
                low = 0
                for high, (y, _, _) in enumerate(strip):
                    while y - strip[low][0] > self.span:
                        low += 1
                    if high + 1 - low > len(best):
                        best = strip[low:high + 1]
        if self.last is not None and not 0 < now - self.last <= 2:
            self.count, self.sent = 0, False
        self.last = now
        if len(best) < 6:
            self.count = 0
            self.missing += 1
            if self.missing >= self.frames:
                self.sent = False
            return []
        self.missing = 0
        center = tuple(sum(p[k] for p in best) / len(best) for k in (0, 1))
        if self.center and math.dist(center, self.center) > self.span:
            self.count, self.sent = 0, False
        self.center = center
        self.count += 1
        if self.count < self.frames or self.sent:
            return []
        self.sent = True
        return [i for _, _, i in best]


def compute_iou(a, b):
    def area(x):
        return max(0, x[2] - x[0]) * max(0, x[3] - x[1])

    overlap = area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])
    return overlap / max(1e-10, area(a) + area(b) - overlap)


def width(d):
    return d["x2"] - d["x1"]


def height(d):
    return d["y2"] - d["y1"]


def center(d):
    return ((d["x1"] + d["x2"]) / 2, (d["y1"] + d["y2"]) / 2)


def nearby(d, sample):
    """Limit short-gap re-association to similar objects in the same area."""
    candidates = [
        other for other in sample if other["label"] == d["label"]
        and 0.4 * width(d) <= width(other) <= 2.2 * width(d)
        and 0.4 * height(d) <= height(other) <= 2.2 * height(d)
        and math.dist(center(d), center(other)) < min(0.16, 1.5 * width(d))
    ]
    return min(candidates, key=lambda b: math.dist(center(d), center(b)), default=None)


def side_impact(vehicle, bike, history, now):
    """Look for closing, edge contact, then a reversal of the bike's lateral motion."""
    for t, sample in reversed(history):
        if now - t > 0.32:
            break
        v, m = nearby(vehicle, sample), nearby(bike, sample)
        if not v or not m:
            continue
        direction = 1 if center(m)[0] > center(v)[0] else -1
        gap = max(m["x1"] - v["x2"], v["x1"] - m["x2"])
        if not -0.45 * width(m) <= gap <= 0.05 * width(m):
            continue
        if abs(v["y2"] - m["y2"]) > 0.35 * height(m):
            continue
        rebound = direction * (center(bike)[0] - center(m)[0])
        if rebound < 0.06 * width(m):
            continue
        for old_t, earlier in reversed(history):
            if not 0.08 <= t - old_t <= 0.4:
                continue
            old_v, old_m = nearby(v, earlier), nearby(m, earlier)
            if not old_m or not old_v:
                continue
            closing = direction * (center(old_m)[0] - center(m)[0])
            old_gap = max(old_m["x1"] - old_v["x2"], old_v["x1"] - old_m["x2"])
            if closing > 0.1 * width(m) and old_gap > 0.06 * width(m):
                return True
    return False


def large_vehicle_impact(vehicle, bike, people, history, now):
    """A rapidly expanding heavy vehicle reaches an occupied stationary bike."""
    if vehicle["label"] not in {"truck", "bus"} or width(vehicle) < 0.35:
        return False
    x = center(bike)[0]
    if not vehicle["x1"] < x < vehicle["x2"]:
        return False
    if not any(bike["x1"] < center(p)[0] < bike["x2"]
               and abs(p["y2"] - bike["y2"]) < 0.1
               and p["y1"] < vehicle["y2"] < center(p)[1] for p in people):
        return False
    earlier = []
    for t, sample in history:
        if now - t > 1.0:
            continue
        v, m = nearby(vehicle, sample), nearby(bike, sample)
        if v and m and math.dist(center(m), center(bike)) < 0.035:
            earlier.append(v)
    return (len(earlier) >= 2 and vehicle["y2"] - min(v["y2"] for v in earlier) > 0.15
            and vehicle["y2"] - earlier[-1]["y2"] > 0.04
            and width(vehicle) * height(vehicle) > 1.6 * width(earlier[0]) * height(earlier[0]))


def rider_impact(bike, person, history, now):
    """Near-field impact from a motorcycle camera with a rapidly approaching person."""
    if bike["y2"] < 0.9 or width(bike) < 0.3 or height(person) < 0.6:
        return False
    if not (bike["x1"] < center(person)[0] < bike["x2"]
            and person["y2"] > bike["y1"] + 0.12 and width(person) > 0.2):
        return False
    previous = person
    growing = 0
    for t, sample in reversed(history):
        if now - t > 0.8:
            break
        old = nearby(previous, sample)
        if old is None or height(old) >= height(previous) or width(old) >= width(previous):
            break
        growing += 1
        previous = old
        if (growing >= 2 and height(person) > 2.2 * height(old)
                and width(person) > 4 * width(old) and old["y2"] < 0.6
                and any(d["label"] == "motorcycle" and d["y2"] > 0.9
                        and width(d) > 0.3 for d in sample)):
            return True
    return False


def road_user_deflection(sample, history, now):
    """Flag a possible sideswipe when a small road user accelerates out of a vehicle's path."""
    vehicles = [v for v in sample if v["label"] in {"car", "bus", "truck"} and v["conf"] >= .35]
    if not vehicles or len(history) < 4:
        return None
    for p in sample:
        if p["label"] != "person" or not 0 < height(p) < .18 or width(p) <= 0:
            continue
        path = [(now, p)]
        for t, boxes in reversed(history):
            if path[-1][0] - t > .4:
                break
            prev = nearby(path[-1][1], boxes)
            if prev and abs(prev["y2"] - p["y2"]) < .4 * height(p):
                path.append((t, prev))
        if len(path) < 5 or sum(d["conf"] >= .45 for _, d in path) < 2:
            continue
        for t, contact in path[2:-1]:
            dt = now - t
            if not .35 <= dt <= .8:
                continue
            dx = center(p)[0] - center(contact)[0]
            if abs(dx) < 1.5 * width(contact):
                continue
            before = [(s, q) for s, q in path if .4 <= t-s <= .85]
            if not before:
                continue
            s, q = before[-1]
            if abs(center(contact)[0] - center(q)[0]) / (t-s) > .65 * abs(dx) / dt:
                continue
            sign = 1 if dx > 0 else -1
            if any(sign * (center(b)[0] - center(a)[0]) > .2 * width(p)
                   for (_, a), (tb, b) in zip(path, path[1:]) if tb >= t):
                continue
            for v in vehicles:
                edge = "x2" if dx > 0 else "x1"
                gap = sign * (center(p)[0] - v[edge])
                if not .25 * width(p) < gap < 1.5 * width(p) or not v["y1"] < p["y2"] < v["y2"]:
                    continue
                old = nearby(v, next(boxes for when, boxes in history if when == t))
                if not old or width(old) < 2 * width(contact):
                    continue
                if (abs(old[edge] - center(contact)[0]) < .5 * width(contact)
                        and old["y1"] < contact["y2"] < old["y2"]
                        and sign * (center(v)[0] - center(old)[0]) > .2 * width(old)
                        and v["y1"] < old["y1"]):
                    return v, p
    return None


def possible_rollover(sample, history, now, aspect):
    """Track a rapid pitch change and vertical rebound across vehicle class changes."""
    def box(d):
        return d["x1"], d["y1"], d["x2"], d["y2"]

    kinds = {"car", "truck", "bus"}
    for vehicle in sample:
        if (vehicle["label"] not in kinds or vehicle["conf"] < .45
                or height(vehicle) < .12 or not 0 < width(vehicle)*aspect < .68*height(vehicle)):
            continue
        path = [(now, vehicle)]
        for when, boxes in reversed(history):
            last, prev = path[-1]
            if last - when > .4 or now - when > 1.5:
                break
            # Use one spatial match per frame, even if YOLO proposes two classes.
            candidates = (d for d in boxes if d["label"] in kinds)
            match = max(candidates, key=lambda d: compute_iou(box(prev), box(d)), default=None)
            if match and compute_iou(box(prev), box(match)) >= .4:
                path.append((when, match))
        if len(path) < 5 or sum(d["conf"] >= .45 for _, d in path) < 4:
            continue
        for i, (start, first) in enumerate(path[4:], 4):
            if now - start < .45 or first["conf"] < .45:
                continue
            if (width(first)*aspect < height(first)
                    or height(vehicle) < 2*height(first)
                    or height(vehicle)*width(first) < 1.7*height(first)*width(vehicle)):
                continue
            # A normal approach enlarges both axes. Require a descent followed
            # by a rebound while the silhouette continues to grow taller.
            for _, peak in path[1:i-1]:
                if (center(peak)[1] - center(first)[1] > .45*height(first)
                        and center(peak)[1] - center(vehicle)[1] > .10*height(vehicle)
                        and height(first) < height(peak) < .93*height(vehicle)):
                    return vehicle
    return None


def vehicle_impact(samples, aspect):
    """Require a closing trajectory, contact and a sudden change in relative motion."""
    if len(samples) < max(4, STREAK):
        return False

    def delta(a, b):
        return ((a[0]-b[0])*aspect, a[1]-b[1])

    def length(v):
        return math.hypot(*v)

    def distance(row):
        return length(delta(row[1], row[2]))

    now, end_a, end_b, _, _ = samples[-1]
    # A contact can be brief. Compare trajectories on either side of it,
    # without carrying a past braking decision into a later approach.
    for i in range(len(samples)-2, 1, -1):
        t, a, b, ba, bb = samples[i]
        after = now-t
        if after > .5:
            break
        if after < .11:
            continue
        h = min(ba[3]-ba[1], bb[3]-bb[1])
        w = min(ba[2]-ba[0], bb[2]-bb[0])
        if min(h, w) <= 0 or abs(ba[3]-bb[3]) > .6*h:
            continue
        dx = min(ba[2], bb[2]) - max(ba[0], bb[0])
        dy = min(ba[3], bb[3]) - max(ba[1], bb[1])
        if dx <= 0 or dy <= 0:
            continue
        deep = compute_iou(ba, bb) >= IOU
        if not deep and dx*dy < .06*w*h:
            continue
        scale = max(.025, math.sqrt(w*aspect*h))
        # Use the longest continuous approach in the last 0.65 seconds.
        start = i
        while start and t-samples[start-1][0] <= .65:
            if distance(samples[start-1]) < distance(samples[start]) - .025*scale:
                break
            start -= 1
        before = t-samples[start][0]
        if i-start < 2 or before < .16:
            continue
        closing = distance(samples[start])-distance(samples[i])
        if closing < .13*scale or closing/before < (.40 if deep else .85)*scale:
            continue
        # Reject gradual queue braking and one-frame box jumps.
        mid = (start+i)//2
        if distance(samples[start])-distance(samples[mid]) < .15*closing:
            continue
        if distance(samples[mid])-distance(samples[i]) < .30*closing:
            continue
        _, first_a, first_b, _, _ = samples[start]
        va, vb = delta(a, first_a), delta(b, first_b)
        ua, ub = delta(end_a, a), delta(end_b, b)
        relative = (va[0]-vb[0], va[1]-vb[1])
        post = (ua[0]-ub[0], ua[1]-ub[1])
        if closing < .65*length(relative):
            continue
        stopped = length(post)/after < .30*length(relative)/before
        rebound = (sum(x*y for x, y in zip(relative, post)) < -.25*length(relative)*length(post)
                   and length(post) > .055*scale)
        if not deep and not rebound:
            # A queue can resemble bumper contact for a single noisy sample.
            if after < .20 or abs(ba[3]-bb[3]) > .45*h or closing/before < 1.1*scale:
                continue
        if not (stopped or rebound):
            continue
        # At least one moving participant must brake hard or reverse.
        for pre, result in ((va, ua), (vb, ub)):
            if length(pre) < .5*closing:
                continue
            if (length(result)/after < .35*length(pre)/before
                    or (rebound and sum(x*y for x, y in zip(pre, result)) < 0)):
                return True
    return False


def recent_path(d, history, now):
    """Associate actual observations backwards, allowing short gaps during contact."""
    path = [(now, d)]
    for t, boxes in reversed(history):
        last, prev = path[-1]
        if last - t > .4:
            break
        match = nearby(prev, boxes)
        if match:
            path.append((t, match))
    return path


def dashcam_impact(sample, history, now, aspect):
    # Require a visible bonnet, an approaching rider, then a rapid change
    # from upright to spread across the bonnet. Approach alone is insufficient.
    for hood in sample:
        if hood["label"] != "car" or width(hood) < .8 or hood["y1"] < .55:
            continue
        for p in sample:
            if (p["label"] != "person" or height(p) < .38 or p["y2"] < hood["y1"]
                    or width(p)*aspect < 1.35*height(p) or not .3 < center(p)[0] < .7):
                continue
            path = recent_path(p, history, now)
            upright = [(t, q) for t, q in path if .1 <= now-t <= .55
                       and q["conf"] >= .55 and height(q) >= .36
                       and width(q)*aspect < height(q)]
            if len(upright) < 2:
                continue
            for t, boxes in history:
                if not .45 <= now-t <= 1.25:
                    continue
                for bike in boxes:
                    if bike["label"] != "motorcycle" or abs(center(bike)[0]-.5) >= .14:
                        continue
                    if any(q["label"] == "person" and q["conf"] >= .5
                           and abs(center(q)[0]-center(p)[0]) < .12
                           and abs(center(q)[0]-center(bike)[0]) < width(bike)
                           and bike["y1"] < q["y2"] <= bike["y2"]
                           and height(q) < .58*height(p) and q["y2"] < hood["y1"]-.08
                           for q in boxes):
                        return hood, p


def trailer_impact(sample, history, now, aspect):
    # A smaller truck moves into the flank of a broad trailer. Look for
    # opposing vertical motion, increasing overlap and a sustained tilt.
    trucks = [d for d in sample if d["label"] == "truck" and height(d) > .15 and width(d) > 0]
    for trailer in trucks:
        if width(trailer)*aspect < 1.8*height(trailer):
            continue
        for cab in trucks:
            if cab["conf"] < .5 or width(cab) > .6*width(trailer):
                continue
            def coverage(a, b):
                return (min(a["x2"], b["x2"]) - max(a["x1"], b["x1"])) / width(a)

            if coverage(cab, trailer) < .8 or abs(cab["y2"]-trailer["y2"]) > .1*height(cab):
                continue
            wide = dict(recent_path(trailer, history, now))
            pairs = [(now-t, a, wide[t]) for t, a in recent_path(cab, history, now)
                     if t in wide and a != wide[t] and width(a) < .6*width(wide[t])]
            if len(pairs) < 5 or not any(.12 <= dt <= .4 and a["conf"] >= .45
                                         for dt, a, b in pairs):
                continue
            prior = [(a, b) for dt, a, b in pairs if .55 <= dt <= 1.6
                     and b["conf"] >= .45 and a["y2"]-cab["y2"] > .23*height(a)
                     and trailer["y2"]-b["y2"] > .025*height(b)
                     and width(cab) > 1.35*width(a)
                     and abs(center(a)[0]-center(b)[0]) >
                     abs(center(cab)[0]-center(trailer)[0]) + .15*width(cab)]
            if len(prior) >= 2:
                return trailer, cab


def displaced_rider(sample, history, now):
    # A rider separates rapidly from two converging vehicles. The second
    # vehicle can disappear behind the first at impact.
    kinds = {"car", "truck", "bus"}
    for rider in sample:
        if rider["label"] != "person" or not .07 < height(rider) < .25:
            continue
        if not any(b["label"] == "motorcycle" and abs(center(b)[0]-center(rider)[0]) < width(b)
                   and b["y1"] < rider["y2"] <= b["y2"] for b in sample):
            continue
        for vehicle in sample:
            if vehicle["label"] not in kinds or vehicle["conf"] < .4:
                continue
            dx = center(rider)[0]-center(vehicle)[0]
            if not .12 < abs(dx) < .35 or abs(center(rider)[1]-center(vehicle)[1]) > .12:
                continue
            if not any(now-t <= .25 and nearby(rider, boxes) for t, boxes in history):
                continue
            contacts = []
            for t, boxes in history:
                if not .25 <= now-t <= .95:
                    continue
                for p in boxes:
                    if (p["label"] != "person" or p["conf"] < .35
                            or (center(rider)[0]-center(p)[0])*math.copysign(1, dx) < .11
                            or abs(center(rider)[1]-center(p)[1]) > .12):
                        continue
                    cars = [b for b in boxes if b["label"] in kinds and b["conf"] >= .3
                            and height(b) > .1 and abs(center(b)[1]-center(p)[1]) < .17]
                    for a, b in combinations(cars, 2):
                        left, right = sorted((a, b), key=lambda d: center(d)[0])
                        if (center(left)[0] < center(p)[0] < center(right)[0]
                                and -.05 < right["x1"]-left["x2"] < .14
                                and max(a["conf"], b["conf"]) >= .55):
                            contacts.append((t, right["x1"]-left["x2"], center(p)[0]))
            if any(t2-t1 >= .2 and gap1-gap2 > .045 and gap2 < .065
                   and abs(x2-x1) < .06 and abs(center(vehicle)[0]-x2) < .1
                   for t1, gap1, x1 in contacts for t2, gap2, x2 in contacts):
                return vehicle, rider


class BicycleTracker:
    """Follow ridden bicycles separately from motor-vehicle contact rules."""

    def __init__(self):
        self.paths = []
        self.people = []

    @staticmethod
    def mounted(bike, person):
        return (abs(center(bike)[0]-center(person)[0]) <= .55*width(bike)
                and bike["y1"]-.2*height(bike) <= person["y2"] <= bike["y2"]+.05
                and person["y1"] < center(bike)[1]
                and height(person) > .45*height(bike))

    def update(self, sample, now, aspect):
        people = [p for p in sample if p["label"] == "person" and height(p) > .06]
        bikes = sorted((b for b in sample if b["label"] == "bicycle"
                        and height(b) > .06 and width(b) > 0),
                       key=lambda b: -b["conf"])
        self.people = [(t, p) for t, p in self.people if now-t <= .3]
        self.paths = [path for path in self.paths if now-path[-1][0] <= 1.8]
        for path in self.paths:
            path[:] = [s for s in path if now-s[0] <= 3.5]
        # Match once per observation. A longer gap is allowed when an
        # overturned bicycle reappears near the last wheel contact point.
        for b in bikes:
            if any(path[-1][0] == now and
                   abs(b["y2"]-path[-1][1]["y2"]) < .3*min(height(b), height(path[-1][1]))
                   and abs(b["x1"]-path[-1][1]["x1"]) < .5*width(b)
                   for path in self.paths):
                continue
            matches = []
            for i, path in enumerate(self.paths):
                t, old, _ = path[-1]
                distance = math.hypot((center(b)[0]-center(old)[0])*aspect,
                                      b["y2"]-old["y2"])
                if distance < min(.25, max(.08, .8*height(old))) and t < now:
                    matches.append((distance + .1*(now-t), i))
            if matches:
                path = self.paths[min(matches)[1]]
            else:
                path = []
                self.paths.append(path)
            rider = max((p for p in people if self.mounted(b, p)),
                        key=lambda p: p["conf"], default=None)
            path.append((now, b, rider))

        previous = self.people
        self.people = previous + [(now, p) for p in people]
        for path in self.paths:
            if len(path) < 4 or max(b["conf"] for _, b, _ in path) < .45:
                continue
            last, bike, rider = path[-1]
            mounted = [(t, b, p) for t, b, p in path if p and width(p)*aspect < height(p)]
            if len(mounted) < 2:
                continue
            # Bike disappears and the rider drops below wheel level, changing
            # from upright to horizontal across two real observations.
            if .1 <= now-last <= .95 and now-mounted[-1][0] <= 1.4:
                _, old, upright = mounted[-1]
                for p in people:
                    if (p["y2"] < bike["y2"]+.45*height(old)
                            or abs(center(p)[0]-center(bike)[0])*aspect > 1.6*height(p)
                            or width(p)*aspect < .9*height(p)
                            or width(p) < 1.8*width(upright)):
                        continue
                    if any(t > last and q["conf"] >= .45 and width(q)*aspect >= .9*height(q)
                           and math.dist(center(p), center(q)) < .4*height(p)
                           for t, q in previous):
                        self.paths.remove(path)
                        return p
            # Confirm the toppled bike even when the rider is occluded.
            if last == now and not rider and width(bike)*aspect > 1.45*height(bike):
                if not any(.05 <= now-t <= .6 and not p and width(b)*aspect > 1.4*height(b)
                           for t, b, p in path):
                    continue
                if sum(.45 <= now-t <= 3.5 and height(b) > 1.55*height(bike)
                       and width(b)*aspect < .85*height(b) and p["conf"] >= .3
                       for t, b, p in mounted) >= 2:
                    self.paths.remove(path)
                    return bike


class Tracker:
    def __init__(self):
        self.seq = 0
        self.old = {}
        self.recent = []
        self.missing = {}
        self.riders = {}
        self.history = []
        self.road_history = []
        self.deflection_until = 0
        self.rollover_until = 0
        self.cycles = BicycleTracker()
        self.cycle_until = 0
        self.until = {}
        self.at = 0

    def update(self, detections, now, roi=(0, 0, 1, 1), road_candidates=None, aspect=None):
        dt = now - self.at
        self.at = now
        if not 0 < dt <= .55:
            self.old.clear()
            self.recent.clear()
            self.missing.clear()
            self.riders.clear()
            self.history.clear()
            self.road_history.clear()
            self.cycles = BicycleTracker()
        points = {}
        candidates = []
        for i, d in enumerate(detections):
            if d["label"] not in {"car", "truck", "motorcycle", "bus"}:
                continue
            box = tuple(d[k] for k in ("x1", "y1", "x2", "y2"))
            pos = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
            if not (roi[0] <= pos[0] <= roi[2] and roi[1] <= pos[1] <= roi[3]):
                continue
            points[i] = (pos, box, d["label"])
            for t, (p, b, label) in self.old.items():
                dist = math.dist(pos, p)
                overlap = compute_iou(box, b)
                compatible = (label == d["label"] or
                              ("motorcycle" not in (label, d["label"]) and overlap >= .50))
                if compatible and dist < min(.15, max(.035, 1.3*max(b[2]-b[0], b[3]-b[1]))):
                    candidates.append((dist + .04*(1-overlap) + .025*(label != d["label"]), i, t))
        match = {}
        used = set()
        for _, i, t in sorted(candidates):
            if i not in match and t not in used:
                match[i] = t
                used.add(t)
        # Retain unmatched identities across short gaps with a strong spatial match.
        # Never synthesize a detection or count an absent frame as contact.
        recovered = []
        for i, (_, box, label) in points.items():
            if i in match:
                continue
            for t, (seen, old_box, old_label) in self.missing.items():
                overlap = compute_iou(box, old_box)
                if label == old_label and now-seen <= .40 and overlap >= .5:
                    recovered.append((-overlap, i, t))
        for _, i, t in sorted(recovered):
            if i not in match and t not in used:
                match[i] = t
                used.add(t)
        self.missing = {t: entry for t, entry in self.missing.items()
                        if t not in used and now-entry[0] <= .4}
        self.missing.update({t: (now-dt, box, label)
                             for t, (_, box, label) in self.old.items() if t not in used})
        tracks, indices = {}, {}
        for i, (pos, box, label) in points.items():
            if i in match:
                t = match[i]
            else:
                self.seq += 1
                t = self.seq
            tracks[t] = (pos, box, label)
            indices[t] = i
        alerts = []
        self.recent = [(t, s) for t, s in self.recent if now-t <= 1.2]
        self.recent.append((now, tracks))
        self.until = {k: v for k, v in self.until.items() if v > now}
        for a, b in combinations(sorted(tracks), 2):
            key = (a, b)
            pa, ba, _ = tracks[a]
            pb, bb, _ = tracks[b]
            if (key in self.until or abs(pa[0]-pb[0]) > (ba[2]-ba[0]+bb[2]-bb[0])
                    or abs(pa[1]-pb[1]) > (ba[3]-ba[1]+bb[3]-bb[1])):
                continue
            samples = [(t, s[a][0], s[b][0], s[a][1], s[b][1])
                       for t, s in self.recent if a in s and b in s]
            if vehicle_impact(samples, aspect or 1):
                alerts.append((indices[a], indices[b]))
                self.until[key] = now + COOLDOWN
        # A falling motorcycle may cover only a small part of a large truck.
        # Require prior motion, a rapid loss of height, a lower center and
        # sustained proximity at road level. No alert on proximity alone.
        riders = {}
        for t, (pos, box, label) in tracks.items():
            if label != "motorcycle":
                continue
            history = [s for s in self.riders.get(t, []) if now - s[0] <= 1.8]
            h = box[3] - box[1]
            w = box[2] - box[0]
            if h <= 0 or w <= 0:
                continue
            nearby = set()
            for u, (_, other, kind) in tracks.items():
                if kind == "motorcycle" or abs(other[3]-box[3]) > 0.55*h:
                    continue
                dx = min(box[2], other[2]) - max(box[0], other[0])
                dy = min(box[3], other[3]) - max(box[1], other[1])
                if dx > 0.15*w and dy > 0.35*h:
                    nearby.add(u)
            history.append((now, pos, w, h, nearby))
            riders[t] = history
            if len(history) < STREAK:
                continue
            contact = set.intersection(*(s[4] for s in history[-STREAK:]))
            if not contact:
                continue
            for when, start, width, height, _ in history[:-1]:
                if not 0.35 <= now-when <= 1.8:
                    continue
                if (h < 0.74*height and w/h > 1.4*width/height
                        and pos[1]-start[1] > 0.13*height
                        and abs(pos[0]-start[0]) > 0.12*width):
                    other = min(contact)
                    key = tuple(sorted((t, other)))
                    if key not in self.until:
                        alerts.append((indices[t], indices[other]))
                        self.until[key] = now + COOLDOWN
                    break
        self.riders = riders
        # Brief contact may never satisfy sustained IoU, particularly when the
        # two participants differ greatly in size or the camera is moving.
        self.history = [(t, s) for t, s in self.history if now - t <= 1.0]
        people = {i: d for i, d in enumerate(detections)
                  if d["label"] == "person" and not d.get("crowd_only") and roi[0] <= center(d)[0] <= roi[2]
                  and roi[1] <= center(d)[1] <= roi[3]}
        if len(self.history) >= max(2, STREAK - 1):
            for a, (_, _, label) in tracks.items():
                if label != "motorcycle":
                    continue
                bike = detections[indices[a]]
                for b, (_, _, kind) in tracks.items():
                    key = tuple(sorted((a, b)))
                    if kind == "motorcycle" or key in self.until:
                        continue
                    v = detections[indices[b]]
                    if (side_impact(v, bike, self.history, now)
                            or large_vehicle_impact(v, bike, people.values(), self.history, now)):
                        alerts.append((indices[a], indices[b]))
                        self.until[key] = now + COOLDOWN
                for i, p in people.items():
                    if (a, -1) not in self.until and rider_impact(bike, p, self.history, now):
                        alerts.append((indices[a], i))
                        self.until[(a, -1)] = now + COOLDOWN
        self.history.append((now, [detections[i] for i in points] + list(people.values())))
        vehicle_indices = list(points)
        if road_candidates is not None:
            sample = [d for d in road_candidates if roi[0] <= center(d)[0] <= roi[2]
                      and roi[1] <= center(d)[1] <= roi[3]]
            if aspect:
                fall = self.cycles.update(sample, now, aspect)
                if fall and not alerts and now >= self.cycle_until:
                    if fall not in detections:
                        detections.append(fall)
                    index = detections.index(fall)
                    detections[index]["cyclist_fall"] = True
                    if fall["label"] == "bicycle":
                        vehicle_indices.append(index)
                    alerts.append((index,))
                    self.cycle_until = now + 3
            self.road_history = [(t, s) for t, s in self.road_history if now - t <= 1.7]
            if not alerts and aspect and now >= self.rollover_until:
                rolled = possible_rollover(sample, self.road_history, now, aspect)
                if rolled is not None:
                    if rolled not in detections:
                        detections.append(rolled)
                    index = detections.index(rolled)
                    if index not in vehicle_indices:
                        vehicle_indices.append(index)
                    alerts.append((index,))
                    self.rollover_until = now + COOLDOWN
            bikes = [detections[i] for i in points if detections[i]["label"] == "motorcycle"]
            if not alerts and now >= self.deflection_until:
                hit = road_user_deflection(sample, self.road_history, now)
                if not hit and aspect:
                    hit = (dashcam_impact(sample, self.road_history, now, aspect)
                           or trailer_impact(sample, self.road_history, now, aspect)
                           or displaced_rider(sample + bikes, self.road_history, now))
                if hit:
                    pair = []
                    for d in hit:
                        if d not in detections:
                            d = dict(d, impact_only=True)
                            detections.append(d)
                        pair.append(detections.index(d))
                    alerts.append(tuple(pair))
                    for index in pair:
                        if detections[index]["label"] != "person" and index not in vehicle_indices:
                            vehicle_indices.append(index)
                    self.deflection_until = now + COOLDOWN
            self.road_history.append((now, sample + bikes))
        self.old = tracks
        return alerts, vehicle_indices
