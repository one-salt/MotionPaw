"""Short, image-validated optical-flow bridges for face and hand detections."""

import cv2
import numpy as np


class DetectionBridge:
    def __init__(self, hold_ms=240):
        self.hold_ms = hold_ms
        self.gray = None
        self.tracks = {"faces": [], "hands": []}

    @staticmethod
    def face_points(face):
        (x, y), (w, h) = face
        return np.float32(
            [(x + dx * w, y + dy * h) for dx in (-0.3, 0, 0.3) for dy in (-0.3, 0, 0.3)]
        )

    def move(self, old, gray, now):
        if self.gray is None or now - old["seen"] > self.hold_ms:
            return None
        points = old["points"].reshape(-1, 1, 2).astype(np.float32)
        moved, ok, _ = cv2.calcOpticalFlowPyrLK(
            self.gray, gray, points, None, winSize=(21, 21), maxLevel=2
        )
        if moved is None:
            return None
        back, reverse_ok, _ = cv2.calcOpticalFlowPyrLK(
            gray, self.gray, moved, None, winSize=(21, 21), maxLevel=2
        )
        if back is None:
            return None
        good = (
            (ok.ravel() != 0)
            & (reverse_ok.ravel() != 0)
            & (np.linalg.norm(back - points, axis=2).ravel() < 1.8)
        )
        if good.sum() < max(5, len(points) // 2):
            return None
        delta = np.median((moved - points).reshape(-1, 2)[good], axis=0)
        if np.linalg.norm(delta) > 65:
            return None
        translated = old["points"] + delta
        h, w = gray.shape
        center = translated.mean(axis=0)
        if not (0 <= center[0] < w and 0 <= center[1] < h):
            return None
        return old | {"points": translated, "delta": delta}

    def update(self, image, hands, faces, now):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        outputs = {}
        for kind, detections in (("hands", hands), ("faces", faces)):
            current = []
            for item in detections:
                points = (
                    np.float32([p[:2] for p in item["points"]])
                    if kind == "hands"
                    else self.face_points(item)
                )
                current.append({"points": points, "item": item, "seen": now})
            bridged = []
            for old in self.tracks[kind]:
                moved = self.move(old, gray, now)
                if moved is None:
                    continue
                center = moved["points"].mean(axis=0)
                radius = max(25, float(np.ptp(moved["points"], axis=0).max()))
                if any(np.linalg.norm(n["points"].mean(axis=0) - center) < radius for n in current):
                    continue
                dx, dy = moved["delta"]
                if kind == "hands":
                    item = moved["item"]
                    item = item | {
                        "points": [
                            (float(p[0] + dx), float(p[1] + dy), p[2]) for p in item["points"]
                        ],
                        "gesture": "UNKNOWN",
                        "direction": "",
                        "issue": "短时光流跟踪",
                        "tracked": True,
                    }
                else:
                    (x, y), size = moved["item"]
                    item = ((float(x + dx), float(y + dy)), size)
                moved["item"] = item
                bridged.append(moved)
            self.tracks[kind] = current + bridged
            outputs[kind] = [t["item"] for t in self.tracks[kind]]
        self.gray = gray
        return outputs["hands"], outputs["faces"]
