import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

MOVE = {"FORWARD", "LEFT", "RIGHT"}
TICK = 20
REFRESH = 100
TIMEOUT = 120
TOKEN = 150
WATCHDOG = 350
ROOT = Path(__file__).resolve().parents[1]


def settings(path=ROOT / "config.toml"):
    with Path(path).open("rb") as f:
        cfg = tomllib.load(f)
    c, v, g = (cfg[k] for k in ("control", "vision", "gimbal"))
    for k, limit in {
        "fresh_ms": 300,
        "motion_ms": 800,
        "ready_ms": 10000,
        "heartbeat_ms": 300,
        "max_gap_ms": 200,
    }.items():
        if type(c[k]) is not int or not 0 < c[k] <= limit:
            raise ValueError(k)
    for k, minimum in {
        "lock_ms": 1000,
        "neutral_ms": 500,
        "confirm_ms": 400,
        "min_samples": 3,
    }.items():
        if type(c[k]) is not int or c[k] < minimum:
            raise ValueError(k)
    if not (
        0.65 <= v["visibility"] <= 1
        and 0.12 <= v["shoulder_ratio"] <= 1
        and 0 < v["jump_widths"] <= 1
        and 1 < v["scale_ratio"] <= 2
    ):
        raise ValueError("vision")
    if not (
        g["pan_sign"] in (-1, 1)
        and g["tilt_sign"] in (-1, 1)
        and 0 < g["speed"] <= 25
        and 0 < g["gain"] <= 60
        and 0 < g["pan_limit"] <= 90
        and 0 < g["tilt_limit"] <= 90
    ):
        raise ValueError("gimbal")
    return cfg


@dataclass(frozen=True)
class Frame:
    stream_id: int
    seq: int
    capture_id: int
    epoch: int
    request_ms: int
    received_ms: int
    width: int
    height: int
    content_id: str  # simulated JPEG fingerprint
    people: list


@dataclass(frozen=True)
class Pose:
    frame: Frame
    done_ms: int
    gesture: str
    center: tuple = ()
    span: float = 0
    error: str = ""


class Camera(Protocol):
    def capture(self, pan: float, tilt: float, hold: bool, deadline_ms: int) -> Frame: ...


class Vision(Protocol):
    def infer(self, frame: Frame, now: int) -> Pose: ...


class Latest:
    """Single producer/consumer slot for the deterministic event loop."""

    def __init__(self):
        self.value = None
        self.overwrites = 0

    def put(self, value):
        self.overwrites += int(self.value is not None)
        self.value = value

    def take(self):
        value, self.value = self.value, None
        return value
