"""Per-frame hand observations, finger counting and preview timing."""

import math

import cv2

from .core import ROOT
from .media import model_bytes

MODEL = ROOT / "models" / "gesture_recognizer.task"
URL = "https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task"
SHA256 = "97952348cf6a6a4915c2ea1496b4b37ebabc50cbbf80571435643c455f2b0482"
NAMES = {
    "Open_Palm": "张掌",
    "Closed_Fist": "握拳",
    "Pointing_Up": "食指指向",
    "Thumb_Up": "拇指向上",
    "Thumb_Down": "拇指向下",
    "Victory": "V 字",
    "ILoveYou": "我爱你",
}
CHAINS = (
    (0, 5, 9, 13, 17, 0),
    (0, 1, 2, 3, 4),
    (5, 6, 7, 8),
    (9, 10, 11, 12),
    (13, 14, 15, 16),
    (17, 18, 19, 20),
)


def direction(points, scale):
    """Only a straight, sufficiently long index projection, in screen coordinates."""
    base, a, b, tip = points[5:9]
    dx, dy = tip[0] - base[0], tip[1] - base[1]
    length = math.hypot(dx, dy)
    arc = math.dist(base, a) + math.dist(a, b) + math.dist(b, tip)
    if length < max(10, 0.55 * scale) or length < 0.85 * arc:
        return ""
    return ("右", "右下", "下", "左下", "左", "左上", "上", "右上")[
        round(math.atan2(dy, dx) * 4 / math.pi) % 8
    ]


def _joint_angle(a, b, c):
    """Return the angle ABC in degrees using only image-plane coordinates."""
    bax, bay = a[0] - b[0], a[1] - b[1]
    bcx, bcy = c[0] - b[0], c[1] - b[1]
    left = math.hypot(bax, bay)
    right = math.hypot(bcx, bcy)
    if left < 1e-6 or right < 1e-6:
        return 0.0
    cosine = max(-1.0, min(1.0, (bax * bcx + bay * bcy) / (left * right)))
    return math.degrees(math.acos(cosine))


def finger_count(points, scale):
    """Count the four long fingers extended from the palm.

    The thumb is intentionally excluded. The control vocabulary uses one to
    four raised fingers, which makes index, index+middle, index+middle+ring,
    and an open four-finger hand easy to reproduce from either hand.
    """
    if scale < 14:
        return None
    wrist = points[0]
    count = 0
    for mcp, pip, dip, tip in ((5, 6, 7, 8), (9, 10, 11, 12),
                               (13, 14, 15, 16), (17, 18, 19, 20)):
        tip_distance = math.dist(points[tip][:2], wrist[:2])
        pip_distance = math.dist(points[pip][:2], wrist[:2])
        straight = _joint_angle(points[mcp], points[pip], points[tip]) >= 135
        extended = tip_distance >= pip_distance * 1.08 and straight
        count += int(extended)
    return count


def observation(points, label, score, width, height):
    if len(points) != 21 or not all(math.isfinite(x) for p in points for x in p):
        return None
    scale = max(math.dist(points[0][:2], points[9][:2]), math.dist(points[5][:2], points[17][:2]))
    fingers = finger_count(points, scale)
    issue = ""
    if any(not (0 <= x < width and 0 <= y < height) for x, y, _ in points):
        issue = "手未完整入镜"
    elif scale < 14:
        issue = "请靠近镜头"
    elif label not in NAMES or not 0.65 <= score <= 1:
        issue = "未确定手势"
    bearing = ""
    if not issue and label == "Pointing_Up":
        bearing = direction(points, scale)
        if not bearing:
            issue = "方向不确定"
    return {
        "points": points,
        "scale": scale,
        "gesture": "UNKNOWN" if issue else label,
        "score": score if math.isfinite(score) else 0,
        "issue": issue,
        "direction": bearing,
        "finger_count": fingers,
        "finger_ready": fingers in (1, 2, 3, 4)
        and issue not in ("手未完整入镜", "请靠近镜头"),
    }


def closeup_conflict(people, hands):
    """Pose can hallucinate a tiny torso inside a foreground hand."""
    if len(people) != 1:
        return False
    left, right = people[0][0][:2], people[0][3][:2]
    for hand in hands:
        if math.dist(left, right) >= hand["scale"]:
            continue
        xs, ys, _ = zip(*hand["points"])
        if all(min(xs) <= x <= max(xs) and min(ys) <= y <= max(ys) for x, y in (left, right)):
            return True
    return False


class HandModel:
    def __init__(self):
        import mediapipe as mp

        self.mp = mp
        v = mp.tasks.vision
        opts = v.GestureRecognizerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_buffer=model_bytes(MODEL, SHA256)),
            running_mode=v.RunningMode.VIDEO,
            num_hands=2,
        )
        self.model = v.GestureRecognizer.create_from_options(opts)

    def infer(self, bgr, timestamp):
        h, w = bgr.shape[:2]
        image = self.mp.Image(
            image_format=self.mp.ImageFormat.SRGB, data=cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        )
        result = self.model.recognize_for_video(image, timestamp)
        hands = []
        for i, landmarks in enumerate(result.hand_landmarks):
            points = [(p.x * w, p.y * h, p.z * w) for p in landmarks]
            classes = result.gestures[i] if i < len(result.gestures) else []
            top = max(classes, key=lambda g: g.score, default=None)
            hand = observation(
                points, top.category_name if top else "", top.score if top else 0, w, h
            )
            if hand:
                hands.append(hand)
        return sorted(hands, key=lambda hand: hand["points"][0][0])

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.model.close()


class HandPreview:
    """Count accepted source frames only. Reset on gaps, jumps or ambiguous matches."""

    def __init__(self, control):
        self.cfg = control
        self.previous = []
        self.last = None

    def update(self, hands, frame):
        t = frame.request_ms
        prev = self.last
        continuous = (
            prev
            and prev.stream_id == frame.stream_id
            and prev.epoch == frame.epoch
            and prev.seq < frame.seq
            and 0 < t - prev.request_ms <= self.cfg["max_gap_ms"]
        )
        matches = []
        for hand in hands:
            candidates = [
                i
                for i, old in enumerate(self.previous)
                if continuous
                and math.dist(old["points"][0][:2], hand["points"][0][:2])
                < min(old["scale"], hand["scale"])
            ]
            matches.append(candidates[0] if len(candidates) == 1 else None)
        updated = []
        for hand, match in zip(hands, matches):
            old = self.previous[match] if match is not None and matches.count(match) == 1 else None
            same = (
                old
                and not hand["issue"]
                and all(old[k] == hand[k] for k in ("gesture", "direction"))
            )
            since = old["since"] if same else t
            count = old["samples"] + 1 if same else 1
            stable = (
                not hand["issue"]
                and t - since >= self.cfg["confirm_ms"]
                and count >= self.cfg["min_samples"]
            )
            finger_same = (
                old
                and hand["finger_ready"]
                and old.get("finger_ready")
                and old.get("finger_count") == hand["finger_count"]
            )
            finger_since = old.get("finger_since", t) if finger_same else t
            finger_samples = old.get("finger_samples", 0) + 1 if finger_same else 1
            finger_stable = (
                hand["finger_ready"]
                and t - finger_since >= self.cfg["confirm_ms"]
                and finger_samples >= self.cfg["min_samples"]
            )
            updated.append(
                hand
                | {
                    "since": since,
                    "samples": count,
                    "stable": stable,
                    "finger_since": finger_since,
                    "finger_samples": finger_samples,
                    "finger_stable": finger_stable,
                }
            )
        self.last, self.previous = frame, updated
        return updated
