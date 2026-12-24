"""Hand observations, finger hysteresis, landmark smoothing and command debounce."""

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
FINGER_CHAINS = ((5, 6, 7, 8), (9, 10, 11, 12), (13, 14, 15, 16), (17, 18, 19, 20))
# Entering "extended" is a little easier than the old single threshold; once
# extended, a finger has to fold further before it is counted as retracted.
# The gap is intentional: a fingertip resting near the threshold must not make
# the chosen direction alternate from frame to frame.
FINGER_ENTER_ANGLE = 132.0
FINGER_HOLD_ANGLE = 120.0
FINGER_ENTER_RATIO = 1.06
FINGER_HOLD_RATIO = 1.01
# Short switch filter for already-running hand commands.  The first ready
# count is still emitted immediately; only *changes* have to win two of the
# last three frames or remain the same candidate for at least 80 ms.
HAND_SWITCH_WINDOW = 3
HAND_SWITCH_VOTES = 2
HAND_SWITCH_MS = 80


def _smoothing_factor(cutoff, dt):
    """One-Euro low-pass alpha for a cutoff in hertz and a step in seconds."""
    tau = 1.0 / (2.0 * math.pi * cutoff)
    return 1.0 / (1.0 + tau / dt)


class OneEuroFilter:
    """Small scalar One-Euro filter (Casiez et al.), in the signal's own units."""

    def __init__(self, min_cutoff=1.2, beta=0.04, derivative_cutoff=1.0):
        if not (0 < min_cutoff and derivative_cutoff > 0 and beta >= 0):
            raise ValueError("One-Euro parameters")
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.derivative_cutoff = derivative_cutoff
        self.reset()

    def reset(self):
        self.initialized = False
        self.value = 0.0
        self.previous_input = 0.0
        self.derivative = 0.0

    def filter(self, value, dt):
        """Add a sample after ``dt`` seconds; the first sample is never delayed."""
        if not dt > 0:
            self.reset()
            self.initialized = True
            self.value = self.previous_input = value
            return value
        if not self.initialized:
            self.initialized = True
            self.value = self.previous_input = value
            return value
        derivative = (value - self.previous_input) / dt
        alpha_d = _smoothing_factor(self.derivative_cutoff, dt)
        self.derivative = alpha_d * derivative + (1 - alpha_d) * self.derivative
        cutoff = self.min_cutoff + self.beta * abs(self.derivative)
        alpha = _smoothing_factor(cutoff, dt)
        self.value = alpha * value + (1 - alpha) * self.value
        self.previous_input = value
        return self.value


class LandmarkSmoother:
    """One-Euro smoothing over all 21 (x, y, z) landmarks.

    Coordinates stay in pixels, so beta is expressed in pixels/second rather
    than normalized-image units.  The three axes share the frame timestamps,
    while each axis keeps its own derivative estimate and low-pass state.
    """

    def __init__(self, min_cutoff=1.2, beta=0.04, derivative_cutoff=1.0):
        self.filters = [
            OneEuroFilter(min_cutoff, beta, derivative_cutoff) for _ in range(21 * 3)
        ]
        self.last_ms = None

    def reset(self):
        for item in self.filters:
            item.reset()
        self.last_ms = None

    def update(self, points, timestamp_ms):
        dt = None
        if self.last_ms is not None:
            dt = (timestamp_ms - self.last_ms) / 1000.0
            if not 0 < dt <= 0.25:
                self.reset()
                dt = None
        self.last_ms = timestamp_ms
        smoothed = []
        for point, filters in zip(
            points, (self.filters[i : i + 3] for i in range(0, len(self.filters), 3))
        ):
            xyz = []
            for value, item in zip(point, filters):
                # dt == 0 initializes/restarts a filter with this raw sample.
                xyz.append(item.filter(value, dt or 0.0))
            smoothed.append(tuple(xyz))
        return smoothed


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


def finger_flags(points, scale, previous=None):
    """Return which four long fingers are extended, with per-finger hysteresis.

    A new extension uses the easier ENTER thresholds.  An already-extended
    finger keeps its state in the wider HOLD region, which makes it harder
    for a marginal reading to flip the count back and forth.  ``previous`` is
    the previous four-boolean extended tuple for this same tracked hand.
    """
    if scale < 14:
        return None
    wrist = points[0]
    extended = []
    for index, (mcp, pip, dip, tip) in enumerate(FINGER_CHAINS):
        tip_distance = math.dist(points[tip][:2], wrist[:2])
        pip_distance = math.dist(points[pip][:2], wrist[:2])
        ratio = tip_distance / max(pip_distance, 1e-6)
        straight = _joint_angle(points[mcp], points[pip], points[tip])
        held = bool(previous[index]) if previous is not None and index < len(previous) else False
        was_extended = straight >= FINGER_HOLD_ANGLE and ratio >= FINGER_HOLD_RATIO
        entering = straight >= FINGER_ENTER_ANGLE and ratio >= FINGER_ENTER_RATIO
        extended.append(entering or (held and was_extended))
    return tuple(extended)


def finger_count(points, scale, previous=None):
    """Count the four long fingers extended from the palm.

    The thumb is intentionally excluded. The control vocabulary uses one to
    four raised fingers, which makes index, index+middle, index+middle+ring,
    and an open four-finger hand easy to reproduce from either hand.
    """
    flags = finger_flags(points, scale, previous)
    return None if flags is None else sum(flags)


def observation(points, label, score, width, height, previous_fingers=None):
    if len(points) != 21 or not all(math.isfinite(x) for p in points for x in p):
        return None
    scale = max(math.dist(points[0][:2], points[9][:2]), math.dist(points[5][:2], points[17][:2]))
    flags = finger_flags(points, scale, previous_fingers)
    fingers = None if flags is None else sum(flags)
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
        "finger_extended": list(flags) if flags is not None else [],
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
        self.tracks = []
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
        tracks = []
        for hand, match in zip(hands, matches):
            old = self.previous[match] if match is not None and matches.count(match) == 1 else None
            state = self.tracks[match] if old is not None else None
            smooth = state["smoother"] if state is not None else LandmarkSmoother()
            smoothed_points = smooth.update(hand["points"], t)
            raw_issue = hand["issue"]
            label = hand["gesture"] if hand["gesture"] in NAMES else ""
            refined = observation(
                smoothed_points,
                label,
                hand["score"],
                frame.width,
                frame.height,
                previous_fingers=state["fingers"] if state is not None else None,
            )
            if refined is None:
                continue
            if raw_issue in ("手未完整入镜", "请靠近镜头"):
                # Smoothing must never turn an anatomically rejected raw
                # projection into a usable one.
                refined |= {"issue": raw_issue, "gesture": "UNKNOWN"}
            hand = refined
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
            # Command debounce lives on the matched hand track.  The raw
            # geometry fields above remain immediate for display/hysteresis;
            # finger_command is the count the supervisor is allowed to use.
            if state is None:
                state = {
                    "smoother": smooth,
                    "fingers": (),
                    "command": None,
                    "recent": [],
                    "candidate": None,
                    "candidate_since": t,
                    "candidate_samples": 0,
                    "last_raw": None,
                }
            state["smoother"] = smooth
            state["fingers"] = tuple(hand.get("finger_extended", ()))
            state["raw_wrist"] = hand["points"][0][:2]
            command = state["command"]
            recent = state["recent"]
            ready = hand["finger_ready"] and hand["finger_count"] in (1, 2, 3, 4)
            current = hand["finger_count"]
            if ready:
                recent.append((t, current))
                state["recent"] = recent = recent[-HAND_SWITCH_WINDOW:]
                if command is None:
                    # First valid count: no waiting and no vote.
                    command = current
                    recent = []
                    state["candidate"] = None
                    state["candidate_samples"] = 0
                elif current == command:
                    state["candidate"] = None
                    state["candidate_samples"] = 0
                else:
                    if state["candidate"] == current and state["last_raw"] == current:
                        state["candidate_samples"] += 1
                    else:
                        state["candidate"] = current
                        state["candidate_since"] = t
                        state["candidate_samples"] = 1
                    votes = sum(1 for _, value in recent if value == current)
                    dwell = (
                        state["candidate_samples"] >= 2
                        and t - state["candidate_since"] >= HAND_SWITCH_MS
                    )
                    if votes >= HAND_SWITCH_VOTES or dwell:
                        command = current
                        recent = []
                        state["candidate"] = None
                        state["candidate_samples"] = 0
                state["command"] = command
                state["recent"] = recent
                state["last_raw"] = current
            else:
                state["recent"] = recent = []
                state["candidate"] = None
                state["candidate_samples"] = 0
                state["last_raw"] = None
            # Do not emit the old count on a frame that shows a different
            # unconfirmed candidate.  The supervisor's existing short hold
            # keeps the already-running action while this fresh frame loses
            # the vote; when not already moving, no old action is armed.
            finger_command = command if ready and command == current else None
            updated.append(
                hand
                | {
                    "since": since,
                    "samples": count,
                    "stable": stable,
                    "finger_since": finger_since,
                    "finger_samples": finger_samples,
                    "finger_stable": finger_stable,
                    "finger_command": finger_command,
                    "finger_command_switch_ms": HAND_SWITCH_MS,
                }
            )
            tracks.append(state)
        self.last, self.previous, self.tracks = frame, updated, tracks
        return updated
