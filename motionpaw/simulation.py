"""Deterministic simulation. File I/O is outside the control loop."""

import json
from pathlib import Path
from uuid import uuid4

from . import __version__
from .core import TICK, settings
from .robot import SimLink, VirtualDog
from .supervisor import Supervisor


class Clock:
    def __init__(self):
        self.ms = 0

    def until(self, end):
        if end < self.ms:
            raise ValueError("time reversed")
        while self.ms <= end:
            yield self.ms
            self.ms += 10  # 10 ms virtual device timer, 20 ms PC scheduler


class Simulation:
    def __init__(self, cfg=None, *, arm_gestures=True):
        self.cfg = cfg or settings()
        self.log = []
        self.clock = Clock()
        self.alive = True
        self.dog = VirtualDog(self.emit, self.cfg["control"]["motion_ms"])
        self.link = SimLink(self.dog, self.emit)
        # The deterministic simulator keeps the legacy arm-gesture state
        # machine available for safety coverage. The desktop runtime passes
        # the user's arm_gestures switch explicitly.
        self.pc = Supervisor(self.cfg, self.link, self.emit, arm_gestures=arm_gestures)

    def emit(self, event, **data):
        pc = getattr(self, "pc", None)
        self.log.append(
            {
                "ms": self.clock.ms,
                "event": event,
                "stream_id": pc.stream if pc else 1,
                "seq": pc.seq if pc else -1,
                "epoch": pc.epoch if pc else 0,
                "state": "TERMINATED" if not self.alive else pc.state if pc else "INIT",
            }
            | data
        )

    def inject(self, row):
        events = row.get("events", [])
        if "wifi_down" in events:
            self.link.online = False
        if "wifi_up" in events:
            self.link.online = True
        if "drop_ack" in events:
            self.link.drop = True
        if "delay" in events:
            self.link.delay = True
        if "pan_at_limit" in events:
            self.pc.gimbal.angles[0] = self.cfg["gimbal"]["pan_limit"]
        if "reboot" in events:
            self.dog.reboot()
        if "ui_hang" in events:
            self.pc.ui = False
        if "ui_resume" in events:
            self.pc.ui = True
        if "kill" in events:
            self.alive = False
            self.emit("pc_terminated")

    def run_desktop(self, rows):
        """Desktop logs include every PC tick with actual scheduler jitter."""
        self.pc.gimbal.fixed_view = True
        last = -1
        for row in rows:
            now = row["ms"]
            if not row.get("desktop") or type(now) is not int or now <= last:
                raise ValueError("unordered desktop ticks")
            self.clock.ms = last = now
            self.dog.tick(now)
            self.pc.ui = row.get("heartbeat_ok", True)
            if row.get("initializing"):
                self.pc.ui_time = now
            self.emit("input", row=row)
            self.pc.tick(now, row)
            if "exit" in row.get("events", []):
                break
        self.pc.now = last
        self.pc.stop("exit")
        for _ in range(2):
            self.clock.ms += 100
            self.dog.tick(self.clock.ms)
            self.link.tick(self.clock.ms)
        self.emit("end", output=self.dog.action)
        return self.log

    def run(self, rows):
        rows = list(rows)
        if rows and rows[0].get("desktop"):
            return self.run_desktop(rows)
        timeline = {}
        last = -1
        for row in rows:
            t = row["ms"]
            if type(t) is not int or t <= last or t % TICK:
                raise ValueError("expected increasing, nonnegative 20 ms timestamps")
            timeline[t] = row
            last = t
        if not timeline:
            raise ValueError("empty input")
        # Allow retries and independent device expiry after the last callback.
        for now in self.clock.until(last + TICK + 400):
            self.dog.tick(now)
            self.link.deliver_late(now)
            if not self.alive or now % TICK:
                continue
            row = timeline.get(now, {})
            if row:
                self.emit("input", row=row)
                self.inject(row)
            if self.alive:
                self.pc.tick(now, {"events": ["exit"]} if now == last + TICK else row)
        self.emit(
            "end",
            pc_alive=self.alive,
            output=self.dog.action,
            frame_overwrites=self.pc.frames.overwrites,
            pose_overwrites=self.pc.poses.overwrites,
        )
        return self.log


def read_rows(path):
    with Path(path).open(encoding="utf-8-sig") as f:
        for line in f:
            if not line.strip():
                continue
            item = json.loads(line)
            if "event" not in item:
                yield item
            elif item["event"] == "input":
                yield item["row"]


def save(sim, mode, path):
    run_id = uuid4().hex
    directory = Path(path) / run_id
    directory.mkdir(parents=True)
    snapshot = {
        "version": __version__,
        "mode": mode,
        "run_id": run_id,
        "simulated": True,
        "config": sim.cfg,
    }
    (directory / "config.json").write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    with (directory / "events.jsonl").open("w", encoding="utf-8") as out:
        for item in sim.log:
            print(json.dumps({"run_id": run_id, "simulated": True} | item), file=out)
    return directory
