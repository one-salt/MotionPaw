"""Real-time desktop workers. Only the control worker owns Supervisor and SimLink."""

import csv
import json
from collections import deque
from pathlib import Path
from queue import Empty, Full, Queue, SimpleQueue
from threading import Event, Lock, Thread
from time import perf_counter_ns, sleep
from uuid import uuid4

import numpy as np

from . import __version__
from .core import Frame, TICK
from .hands import SHA256 as HAND_SHA256
from .hands import HandModel, HandPreview, closeup_conflict
from .media import SHA256, Landmarker, fps_of, frame_data, open_source
from .robot import SimLink, VirtualDog, WavegoLink
from .samples import frame
from .supervisor import Supervisor
from .temporal import DetectionBridge
from .tracking import TargetTracker
from .tracking import candidates as tracking_candidates


def ms():
    return perf_counter_ns() // 1_000_000


class Slot:
    def __init__(self):
        self.lock = Lock()
        self.value = None
        self.drops = 0

    def put(self, value):
        with self.lock:
            if self.value is not None:
                self.drops += 1
            self.value = value

    def take(self):
        with self.lock:
            value, self.value = self.value, None
            return value


class Journal:
    def __init__(self, folder, config, robot_simulated=True):
        self.run_id = uuid4().hex
        self.folder = Path(folder) / self.run_id
        self.queue = Queue(4096)
        self.error = ""
        self.robot_simulated = robot_simulated
        self.thread = Thread(target=self.write, args=(config,), daemon=True)
        self.thread.start()

    def add(self, entry):
        if self.error:
            return
        try:
            self.queue.put_nowait(entry)
        except Full:
            self.error = "磁盘写入过慢，日志不完整"

    def write(self, config):
        try:
            self.folder.mkdir(parents=True)
            snapshot = {
                "version": __version__,
                "run_id": self.run_id,
                "robot_simulated": self.robot_simulated,
                "hardware_angle_feedback": False,
                "model_sha256": SHA256,
                "hand_model_sha256": HAND_SHA256,
                "config": config,
            }
            (self.folder / "config.json").write_text(
                json.dumps(snapshot, indent=2), encoding="utf-8"
            )
            with (
                (self.folder / "events.jsonl").open("w", encoding="utf-8") as log,
                (self.folder / "events.csv").open("w", encoding="utf-8-sig", newline="") as tab,
            ):
                fields = [
                    "ms",
                    "event",
                    "state",
                    "stream_id",
                    "epoch",
                    "seq",
                    "gesture",
                    "hand_labels",
                    "hand_scores",
                    "hand_stable",
                    "target_count",
                    "target_source",
                    "target_x",
                    "target_y",
                    "follow_pan",
                    "follow_tilt",
                    "follow_state",
                    "reason",
                    "command_seq",
                    "action",
                    "age_ms",
                    "latency_ms",
                    "response_type",
                    "pan_set",
                    "tilt_set",
                ]
                writer = csv.DictWriter(tab, fields, extrasaction="ignore")
                writer.writeheader()
                while True:
                    item = self.queue.get()
                    if item is None:
                        break
                    log.write(
                        json.dumps(
                            {"run_id": self.run_id, "robot_simulated": self.robot_simulated} | item,
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                    writer.writerow(item)
                    if item["event"] in ("transition", "end"):
                        log.flush()
                        tab.flush()
        except OSError as exc:
            self.error = "写盘失败 " + str(exc)

    def close(self):
        if self.thread.is_alive():
            try:
                self.queue.put(None, timeout=0.5)
            except Full:
                return
            self.thread.join(1)


class Source:
    """One generation per source. Detached callbacks never enter a new generation."""

    def __init__(self, source, stream, clock, epoch, limit, start_frame=0):
        self.source, self.stream, self.clock, self.epoch, self.limit = (
            source,
            stream,
            clock,
            epoch,
            limit,
        )
        self.closed = Event()
        self.raw, self.results = Slot(), Slot()
        self.error = ""
        self.gimbal_supported = None
        self.gimbal_angles = None
        self.ready = False
        self.start_frame = self.position = start_frame
        self.total = 0
        self.fps = 0
        self.threads = []
        self.gimbal_lock = Lock()
        self.gimbal_target = None
        self.gimbal_updated = 0
        self.gimbal_hold = False
        if source != "sim":
            self.threads = [Thread(target=self.process, daemon=True)]
            self.threads[0].start()
        else:
            self.ready = True

    def close(self):
        self.closed.set()

    def set_gimbal(self, relative_pan, relative_tilt):
        """Queue a tightly bounded OpenMV servo setpoint for the capture thread."""
        with self.gimbal_lock:
            self.gimbal_target = (
                max(-60, min(60, round(relative_pan))),
                max(-60, min(60, round(relative_tilt))),
            )
            self.gimbal_updated = self.clock()
            self.gimbal_hold = False

    def hold_gimbal(self):
        with self.gimbal_lock:
            self.gimbal_target = None
            self.gimbal_hold = True

    def apply_gimbal(self, cap):
        """Apply one atomic command snapshot in the serial-owning thread."""
        with self.gimbal_lock:
            target = self.gimbal_target
            hold = self.gimbal_hold
            self.gimbal_hold = False
            fresh = self.clock() - self.gimbal_updated < self.limit
        if target is not None and fresh:
            cap.set_gimbal(*(90 + angle for angle in target))
        elif (hold or target is not None) and cap.gimbal_angles is not None:
            cap.set_gimbal(*cap.gimbal_angles)

    def capture(self):
        cap = None
        try:
            cap = open_source(self.source)
            import cv2

            self.fps = fps_of(cap)
            openmv = isinstance(self.source, str) and self.source.startswith("openmv:")
            file = type(self.source) is not int and not openmv
            if file:
                self.total = max(0, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
                if self.start_frame and not cap.set(cv2.CAP_PROP_POS_FRAMES, self.start_frame):
                    raise ValueError("此视频不支持跳转")
            start = self.clock()
            seq = 0
            self.ready = True
            while not self.closed.is_set():
                if openmv:
                    self.apply_gimbal(cap)
                if file:
                    due = start + seq * 1000 / self.fps
                    self.closed.wait(max(0, (due - self.clock()) / 1000))
                    if self.closed.is_set():
                        break
                request = min(self.clock(), int(due)) if file else self.clock()
                epoch = self.epoch()
                ok, image = cap.read()
                if openmv:
                    self.gimbal_supported = getattr(cap, "supports_gimbal", None)
                    self.gimbal_angles = getattr(cap, "gimbal_angles", None)
                received = self.clock()
                if not ok:
                    if file and seq and self.total and seq + self.start_frame >= self.total:
                        self.closed.wait(0.12)
                    self.error = "录像结束或读取中断" if file else "摄像头断开"
                    return
                if not file and not seq and received - request >= self.limit:
                    # A cold camera driver can spend seconds on the first read.
                    # Never submit its buffered startup frame.
                    seq += 1
                    continue
                if received - request >= self.limit:
                    self.hold_gimbal()
                    continue
                seq += 1
                self.raw.put((image, seq + self.start_frame, request, received, epoch))
                if not file:
                    sleep(0.001)
        except Exception as exc:
            self.error = str(exc)
        finally:
            if cap is not None:
                cap.release()

    def process(self):
        try:
            with Landmarker() as model, HandModel() as hand_model:
                bridge = DetectionBridge()
                if self.closed.is_set():
                    return
                # Prime MediaPipe before opening the live source. Its first video
                # inference can take several times longer than steady-state and
                # would otherwise make the first OpenMV frame appear stale.
                warmup = np.zeros((240, 320, 3), dtype=np.uint8)
                warmup_ms = max(0, self.clock())
                model.infer(warmup, warmup_ms)
                hand_model.infer(warmup, warmup_ms)
                worker = Thread(target=self.capture, daemon=True)
                self.threads.append(worker)
                worker.start()
                while not self.closed.is_set():
                    task = self.raw.take()
                    if task is None:
                        sleep(0.002)
                        continue
                    image, seq, request, received, epoch = task
                    if self.clock() - request >= self.limit:
                        self.hold_gimbal()
                        continue
                    people = model.infer(image, request)
                    hands = hand_model.infer(image, request)
                    faces = getattr(model, "heads", [])
                    hands, faces = bridge.update(image, hands, faces, request)
                    data = frame_data(image, people, seq, request, received, self.stream, epoch)
                    if self.clock() - request >= self.limit:
                        self.hold_gimbal()
                        continue
                    self.results.put((image, data, hands, faces))
        except Exception as exc:
            self.error = "视觉异常 " + str(exc)


class Desktop:
    def __init__(self, config, folder, source="sim", robot_endpoint=None):
        self.cfg = config
        self.robot_endpoint = robot_endpoint
        self.robot_simulated = not robot_endpoint
        self.origin = ms()
        self.journal = Journal(folder, config, self.robot_simulated)
        self.now = 0
        self.events = SimpleQueue()
        self.recent = deque(maxlen=8)
        self.times = deque()
        self.last_cmd = self.response = self.reason = ""
        self.output = None
        self.dog = VirtualDog(self.emit, config["control"]["motion_ms"]) if self.robot_simulated else None
        self.link = (
            SimLink(self.dog, self.emit)
            if self.robot_simulated
            else WavegoLink(self.emit, robot_endpoint)
        )
        self.pc = Supervisor(config, self.link, self.emit)
        self.pc.gimbal.fixed_view = True
        self.heartbeat = None
        self.booted = False
        self.pose_name = "NEUTRAL"
        self.offset = (0, 20)
        self.image = None
        self.pressed = None
        self.next_frame = 0
        self.pending_select = False
        self.stream = None
        self.error = ""
        self.retired = []
        self.finished = Event()
        self.thread = Thread(target=self.run, daemon=True)
        self.switch(source)
        self.thread.start()

    def clock(self):
        return ms() - self.origin

    def emit(self, event, **data):
        pc = getattr(self, "pc", None)
        row = {
            "ms": self.now,
            "event": event,
            "state": pc.state if pc else "INIT",
            "stream_id": pc.stream if pc else 1,
            "epoch": pc.epoch if pc else 0,
            "seq": pc.seq if pc else -1,
        } | data
        self.journal.add(row)
        if event == "command":
            self.last_cmd = data["action"]
        if event == "response":
            self.response = data["response_type"]
        if event == "transition":
            self.reason = data["reason"]
            self.recent.appendleft((self.now, data["state"], self.reason))
        if event == "pose":
            self.times.append(self.now)

    def switch(self, source, start_frame=0):
        self.stream = Source(
            source,
            self.pc.stream,
            self.clock,
            lambda: self.pc.epoch,
            self.pc.cfg["fresh_ms"],
            start_frame,
        )
        self.hand_preview = HandPreview(self.pc.cfg)
        self.target_tracker = TargetTracker()
        self.track_candidates = []
        self.track_target = None
        self.track_status = "跟随预览关闭"
        self.track_enabled = False
        self.manual_gimbal = None
        self.track_gimbal = type(self.pc.gimbal)(self.cfg["gimbal"])
        physical = isinstance(source, str) and source.startswith("openmv:")
        if physical:
            self.track_gimbal.cfg = self.cfg["gimbal"] | {
                "pan_sign": -1,
                "tilt_sign": 1,
                "pan_limit": 60,
                "tilt_limit": 60,
            }
        self.track_gimbal.fixed_view = not physical
        self.hands = []
        self.target_tracker.reset()
        self.track_candidates = []
        self.track_target = None
        self.track_gimbal.hold()
        self.track_status = "等待目标" if self.track_enabled else "跟随预览关闭"
        self.image = None
        self.error = ""
        self.pending_select = False
        self.pose_name = "NEUTRAL"
        self.times.clear()
        self.next_frame = self.now
        self.emit(
            "source",
            kind=(
                "sim"
                if source == "sim"
                else "openmv"
                if isinstance(source, str) and source.startswith("openmv:")
                else "camera"
                if type(source) is int
                else "file"
            ),
        )

    def send(self, event, value=None):
        self.events.put((event, value))

    def move_gimbal(self, step=None):
        """Manual recovery uses board setpoints, with follow disabled."""
        self.track_enabled = False
        self.manual_gimbal = None
        self.track_gimbal.hold()
        self.stream.hold_gimbal()
        self.target_tracker.reset()
        self.track_target = None
        angles = self.stream.gimbal_angles
        if not self.stream.gimbal_supported or angles is None:
            self.track_status = "云台接口未就绪，未发送移动命令"
            return
        target = (0.0, 0.0) if step is None else tuple(
            max(-60, min(60, angle - 90 + delta)) for angle, delta in zip(angles, step)
        )
        self.manual_gimbal = (target, self.now + 8000)
        self.track_status = "正在回中" if step is None else "正在手动调整云台"
        self.emit("gimbal_manual", target=list(target), validation="setpoint_ack_only")

    def update_manual_gimbal(self):
        if self.manual_gimbal is None:
            return
        target, deadline = self.manual_gimbal
        angles = self.stream.gimbal_angles
        reached = angles is not None and all(
            abs(actual - (90 + desired)) <= 0.5 for actual, desired in zip(angles, target)
        )
        if reached or self.now >= deadline:
            self.manual_gimbal = None
            self.stream.hold_gimbal()
            self.track_status = "已到达设定角度，跟随关闭" if reached else "调整超时，已停止"
            self.emit("gimbal_manual_end", reached=reached, validation="setpoint_ack_only")
        else:
            # Refresh while the UI heartbeat is alive so a rate-limited move
            # can finish without extending the serial command freshness limit.
            self.stream.set_gimbal(*target)

    def tick(self):
        pc = self.pc
        events = []
        switch = None
        start_frame = 0
        while True:
            try:
                key, value = self.events.get_nowait()
            except Empty:
                break
            if key == "source":
                switch = value
                start_frame = 0
            elif key == "seek" and self.stream.total and switch is None:
                switch = self.stream.source
                start_frame = max(0, min(self.stream.total - 1, int(value)))
            elif key == "track_select":
                selected = self.target_tracker.select(self.track_candidates, value)
                if selected:
                    self.track_target = selected
                    self.track_status = "目标已锁定"
            elif key == "follow_toggle":
                self.manual_gimbal = None
                self.track_enabled = bool(value)
                if not self.track_enabled:
                    self.track_gimbal.hold()
                    self.stream.hold_gimbal()
                    self.track_status = "跟随预览关闭"
                else:
                    self.track_gimbal.hold()
                    self.target_tracker.reset()
                    if self.stream.gimbal_angles is not None:
                        self.track_gimbal.angles = [a - 90 for a in self.stream.gimbal_angles]
                    self.track_status = "等待目标"
            elif key == "gimbal_center":
                self.move_gimbal()
            elif key == "gimbal_step":
                self.move_gimbal(value)
            elif key == "select":
                self.pending_select = True
            elif key == "pose":
                self.pose_name = value
            elif key == "offset":
                self.offset = value
            elif key == "press":
                self.pressed = value
            else:
                events.append(key)
                if key in ("stop", "takeover", "ui_timeout"):
                    self.manual_gimbal = None
                    self.track_enabled = False
                    self.track_gimbal.hold()
                    self.stream.hold_gimbal()
                    self.track_status = "跟随已停止"
        if self.dog is not None:
            self.dog.tick(self.now)
        initializing = pc.last is None and pc.state == "PREVIEW"
        self.booted = self.booted or (self.heartbeat is not None and not initializing)
        if initializing:
            pc.ui_time = self.now
        pc.ui = (
            initializing or not self.booted or self.now - self.heartbeat <= pc.cfg["heartbeat_ms"]
        )
        if initializing or self.heartbeat is None:
            events = [key for key in events if key not in ("enable", "manual_arm")]
        if not pc.ui:
            events.append("ui_timeout")
            self.track_enabled = False
            self.manual_gimbal = None
            self.track_gimbal.hold()
            self.stream.hold_gimbal()
            self.track_status = "界面心跳超时，跟随已停止"
        self.update_manual_gimbal()
        if self.now <= getattr(self, "previous_tick", -1):
            self.now = self.previous_tick + 1
        row = {"ms": self.now, "events": events, "desktop": True, "press": self.pressed}
        src = self.stream
        if switch is not None:
            src.close()
            self.retired = [t for t in self.retired + src.threads if t.is_alive()]
            events.append("reconnect")
        elif src.error and not self.error:
            self.error = src.error
            self.emit("media_error", reason=self.error)
            src.close()
            events.append("disconnect")
        elif not self.error:
            item = src.results.take()
            if src.source == "sim" and self.now >= self.next_frame:
                self.next_frame = self.now + 95
                item = (
                    None,
                    frame(self.now, self.pose_name, pc.stream, *self.offset) | {"epoch": pc.epoch},
                    [],
                    [],
                )
            if item:
                image, data, hands, faces = item
                if data["received_ms"] > self.now:
                    # The worker finished between clock sampling and slot consumption.
                    self.now = self.clock()
                    row["ms"] = self.now
                # Reject a false selection in idle preview only. Never suppress an active STOP.
                if (
                    pc.state == "PREVIEW"
                    and pc.selected is None
                    and hands
                    and closeup_conflict(data["people"], hands)
                ):
                    data = data | {"people": []}
                row["frame"] = data
                # Stable hand observations are available to the supervisor for
                # gesture-to-motion mapping.
                row["hands"] = self.hand_preview.update(hands, Frame(**data))
                self.hands = row["hands"]
                if self.pending_select and pc.state == "PREVIEW":
                    events.append("select")
                    self.pending_select = False
        row["heartbeat_ok"] = pc.ui
        row["initializing"] = initializing
        self.previous_tick = self.now
        self.emit("input", row=row)
        pc.tick(self.now, row)
        if pc.state != "PREVIEW":
            self.pending_select = False
        if pc.state != "MANUAL":
            self.pressed = None
        if switch is not None:
            self.switch(switch, start_frame)
        elif not pc.camera and not self.error:
            self.error = "图像失效，请重新接入"
            src.close()
        elif (
            "frame" in row
            and pc.last
            and pc.seq == row["frame"]["seq"]
            and pc.last.frame.epoch == row["frame"]["epoch"]
        ):
            self.image = image
            src.position = pc.seq
            # Hand stability was updated before the supervisor tick.
            # Retain raw multi-person observations for the independent framing preview.
            self.track_candidates = tracking_candidates(
                data["people"],
                hands,
                faces,
                data["width"],
                data["height"],
                self.cfg["vision"]["visibility"],
            )
            if self.track_enabled:
                target, self.track_status = self.target_tracker.update(
                    self.track_candidates, pc.last.frame.request_ms
                )
                self.track_target = target
                if target is not None:
                    from .core import Pose

                    tracking_pose = Pose(
                        pc.last.frame, self.now, "TRACKING", target.center, target.span
                    )
                    self.track_gimbal.update(tracking_pose)
                else:
                    self.track_gimbal.hold()
                    self.stream.hold_gimbal()
                if (
                    isinstance(self.stream.source, str)
                    and self.stream.source.startswith("openmv:")
                    and self.track_enabled
                    and self.target_tracker.locked
                    and target is not None
                ):
                    self.stream.set_gimbal(*self.track_gimbal.angles)
                self.emit(
                    "tracking",
                    target_count=len(self.track_candidates),
                    target_source=target.source if target else "",
                    target_x=target.center[0] if target else "",
                    target_y=target.center[1] if target else "",
                    follow_pan=self.track_gimbal.angles[0],
                    follow_tilt=self.track_gimbal.angles[1],
                    follow_state=self.track_status,
                    hardware_output=bool(
                        isinstance(self.stream.source, str)
                        and self.stream.source.startswith("openmv:")
                        and self.track_enabled
                        and self.target_tracker.locked
                        and target is not None
                    ),
                    pan_set=self.stream.gimbal_angles[0] if self.stream.gimbal_angles else None,
                    tilt_set=self.stream.gimbal_angles[1] if self.stream.gimbal_angles else None,
                    camera_source=str(self.stream.source),
                    hardware_validation="setpoint_ack_only",
                )
            if image is not None:
                self.emit(
                    "hands",
                    hands=self.hands,
                    hand_labels="|".join(h["gesture"] for h in self.hands),
                    hand_scores="|".join(f"{h['score']:.3f}" for h in self.hands),
                    hand_stable="|".join(str(int(h["stable"])) for h in self.hands),
                )
        while self.times and self.times[0] <= self.now - 1000:
            self.times.popleft()
        src = self.stream
        self.output = {
            "can_reset": not self.link.retries
            and pc.focus
            and pc.camera
            and pc.ui
            and pc.gimbal_ok
            and pc.source >= pc.epoch_time,
            "now": self.now,
            "state": pc.state,
            "pose": pc.last,
            "image": self.image,
            "hands": self.hands
            if not self.error and self.now - pc.source < pc.cfg["fresh_ms"]
            else [],
            "age": self.now - pc.source if pc.source >= 0 else -1,
            "selected": pc.selected,
            "neutral": pc.neutral,
            "source_ms": pc.source,
            "held": pc.sample - pc.since if pc.candidate else 0,
            "action": self.dog.action if self.dog is not None else getattr(self.link, "action", "STOP"),
            "robot_simulated": self.robot_simulated,
            "robot_endpoint": self.robot_endpoint or "",
            "last_cmd": self.last_cmd,
            "ack": self.response,
            "reason": self.reason,
            "track_candidates": self.track_candidates,
            "track_target": self.track_target,
            "track_status": self.track_status,
            "gimbal_supported": src.gimbal_supported,
            "hardware_gimbal_angles": src.gimbal_angles,
            "track_enabled": self.track_enabled,
            "track_angles": tuple(self.track_gimbal.angles),
            "track_axis_target": self.track_gimbal.target(),
            "target": pc.gimbal.target(),
            "angles": tuple(pc.gimbal.angles),
            "events": list(self.recent),
            "rate": len(self.times),
            "drops": src.raw.drops + src.results.drops,
            "stream": pc.stream,
            "source": src.source,
            "ready": src.ready,
            "position": src.position,
            "total": src.total,
            "error": self.error,
            "log_error": self.journal.error,
        }
        return "exit" in events

    def run(self):
        try:
            deadline = self.clock()
            while True:
                self.now = self.clock()
                if self.tick():
                    break
                deadline = max(self.now + 1, deadline + TICK)
                sleep(max(0, (deadline - self.clock()) / 1000))
        except Exception as exc:
            self.error = "控制异常 " + repr(exc)
            self.emit("control_error", reason=self.error)
        finally:
            self.stream.close()
            self.now = self.clock()
            self.pc.now = self.now
            self.pc.stop("exit")
            for _ in range(2):
                self.finished.wait(0.1)
                self.now = self.clock()
                if self.dog is not None:
                    self.dog.tick(self.now)
                self.link.tick(self.now)
            self.emit(
                "end",
                output=self.dog.action if self.dog is not None else getattr(self.link, "action", "STOP"),
                frame_overwrites=self.stream.raw.drops,
                pose_overwrites=self.stream.results.drops,
            )
            self.finished.set()

    def close(self):
        self.send("exit")
        self.thread.join(1)
        for t in self.retired + self.stream.threads:
            t.join(0.8)
        self.journal.close()
