"""Real-time desktop workers. Only the control worker owns Supervisor and SimLink."""

import csv
import json
from collections import deque
from contextlib import ExitStack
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
from .tracking import HandTracker, TargetTracker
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
                    if item["event"] in (
                        "transition",
                        "end",
                        "pipeline",
                        "link_reconnected",
                        "link_reconnect_failed",
                    ):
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

    def __init__(
        self, source, stream, clock, epoch, limit, start_frame=0, live_interval_ms=80,
        hand_only=False,
    ):
        self.source, self.stream, self.clock, self.epoch, self.limit = (
            source,
            stream,
            clock,
            epoch,
            limit,
        )
        self.live_interval_ms = max(40, int(live_interval_ms))
        self.hand_only = hand_only
        self.closed = Event()
        # Control results and visual-only previews deliberately use separate
        # slots. A slow frame may update the screen, but it must never become
        # the Supervisor's latest input or disturb its freshness floor.
        self.raw, self.results, self.preview = Slot(), Slot(), Slot()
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
        self.reconnects = 0
        self.reconnect_attempts = 0
        self.reconnecting = False
        self.last_reconnect_error = ""
        self.last_reconnect_failure = ""
        self.read_ms = self.queue_ms = self.infer_ms = self.frame_ms = 0
        self.max_read_ms = self.max_infer_ms = self.max_frame_ms = 0
        self.link_slow = self.infer_slow = 0
        self.link_dropped = self.infer_dropped = 0
        self.last_slow_stage = ""
        # A single slow success is only a preview-only frame. Two consecutive
        # slow successes are a degrading TCP stream: recycle it proactively
        # instead of waiting for the hard 1.6 s read deadline.
        self.slow_read_ms = max(800, int(limit) * 2)
        self.consecutive_slow_reads = 0
        self.last_reconnect_trigger = ""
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
            network = isinstance(self.source, str) and self.source.startswith("openmv:tcp:")
            file = type(self.source) is not int and not openmv
            if file:
                self.total = max(0, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
                if self.start_frame and not cap.set(cv2.CAP_PROP_POS_FRAMES, self.start_frame):
                    raise ValueError("此视频不支持跳转")
            start = self.clock()
            seq = 0
            live_due = start
            self.ready = True
            while not self.closed.is_set():
                if openmv:
                    self.apply_gimbal(cap)
                if file:
                    due = start + seq * 1000 / self.fps
                    self.closed.wait(max(0, (due - self.clock()) / 1000))
                    if self.closed.is_set():
                        break
                else:
                    live_wait = live_due - self.clock()
                    if live_wait > 0:
                        self.closed.wait(live_wait / 1000)
                        if self.closed.is_set():
                            break
                request = min(self.clock(), int(due)) if file else self.clock()
                epoch = self.epoch()
                try:
                    ok, image = cap.read()
                    if ok and not file:
                        slow_read = self.clock() - request >= self.slow_read_ms
                        self.consecutive_slow_reads = (
                            self.consecutive_slow_reads + 1 if slow_read else 0
                        )
                        if self.consecutive_slow_reads >= 2:
                            self.consecutive_slow_reads = 0
                            self.hold_gimbal()
                            raise OSError("连续两帧读帧过慢，主动重连")
                except OSError as exc:
                    if not network or self.closed.is_set():
                        raise
                    # Wi-Fi can briefly stall even though the board keeps
                    # serving frames. A timed-out socket may be desynced, so
                    # replace it and resume the same live source. While armed,
                    # the Supervisor's source_timeout still forces a STOP; an
                    # idle preview can recover without latching an error.
                    held = getattr(cap, "gimbal_angles", None)
                    self.consecutive_slow_reads = 0
                    self.last_reconnect_trigger = str(exc) or type(exc).__name__
                    cap.release()
                    cap = None
                    delay = 0.15
                    self.reconnecting = True
                    self.last_slow_stage = "reconnect"
                    try:
                        while not self.closed.is_set():
                            self.reconnect_attempts += 1
                            try:
                                cap = open_source(self.source)
                            except OSError as exc:
                                self.last_reconnect_error = str(exc)
                                self.last_reconnect_failure = str(exc)
                                self.closed.wait(delay)
                                delay = min(delay * 2, 0.6)
                                continue
                            if held is not None:
                                try:
                                    cap.gimbal_angles = tuple(held)
                                    cap.set_gimbal(*held)
                                except (AttributeError, ValueError):
                                    pass
                            self.reconnects += 1
                            self.last_reconnect_error = ""
                            break
                    finally:
                        self.reconnecting = False
                    if cap is None:
                        return
                    continue
                if openmv:
                    self.gimbal_supported = getattr(cap, "supports_gimbal", None)
                    self.gimbal_angles = getattr(cap, "gimbal_angles", None)
                received = self.clock()
                if not ok:
                    if file and seq and self.total and seq + self.start_frame >= self.total:
                        self.closed.wait(0.12)
                    self.error = "录像结束或读取中断" if file else "摄像头断开"
                    return
                read_ms = received - request
                if not file:
                    self.read_ms = max(0, read_ms)
                    self.max_read_ms = max(self.max_read_ms, self.read_ms)
                if file and read_ms >= self.limit:
                    self.hold_gimbal()
                    continue
                seq += 1
                if not file and read_ms >= self.limit:
                    # Too old to authorize motion, but still the newest truth
                    # about what the camera sees. Publish it on the visual-only
                    # lane and keep the control lane closed until the next
                    # genuinely fresh frame arrives.
                    self.link_slow += 1
                    self.link_dropped += 1
                    self.last_slow_stage = "link"
                    self.hold_gimbal()
                    preview_data = frame_data(
                        image, [], seq + self.start_frame, request, received, self.stream, epoch
                    )
                    self.preview.put((image, preview_data, [], "link_delayed"))
                    live_due = max(live_due + self.live_interval_ms, received)
                    continue
                self.raw.put((image, seq + self.start_frame, request, received, epoch))
                if not file:
                    live_due = max(live_due + self.live_interval_ms, received)
        except Exception as exc:
            self.error = str(exc)
        finally:
            if cap is not None:
                cap.release()

    def process(self):
        try:
            with ExitStack() as stack:
                hand_model = stack.enter_context(HandModel())
                # The live hand-only path never opens the pose model at all.
                model = None if self.hand_only else stack.enter_context(Landmarker())
                bridge = None if self.hand_only else DetectionBridge()
                if self.closed.is_set():
                    return
                # Prime MediaPipe before opening the live source. Its first video
                # inference can take several times longer than steady-state and
                # would otherwise make the first OpenMV frame appear stale.
                warmup = np.zeros((240, 320, 3), dtype=np.uint8)
                warmup_ms = max(0, self.clock())
                if model is not None:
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
                    started = self.clock()
                    self.queue_ms = max(0, started - received)
                    if started - request >= self.limit:
                        self.infer_slow += 1
                        self.infer_dropped += 1
                        self.last_slow_stage = "inference"
                        self.hold_gimbal()
                        preview_data = frame_data(
                            image, [], seq, request, received, self.stream, epoch
                        )
                        self.preview.put((image, preview_data, [], "inference_delayed"))
                        continue
                    hands = hand_model.infer(image, request)
                    if model is None:
                        people, faces = [], []
                    else:
                        people = model.infer(image, request)
                        faces = getattr(model, "heads", [])
                        hands, faces = bridge.update(image, hands, faces, request)
                    data = frame_data(image, people, seq, request, received, self.stream, epoch)
                    finished = self.clock()
                    self.infer_ms = max(0, finished - started)
                    self.max_infer_ms = max(self.max_infer_ms, self.infer_ms)
                    self.frame_ms = max(0, finished - request)
                    self.max_frame_ms = max(self.max_frame_ms, self.frame_ms)
                    if finished - request >= self.limit:
                        self.infer_slow += 1
                        self.infer_dropped += 1
                        self.last_slow_stage = "inference"
                        self.hold_gimbal()
                        preview_data = frame_data(
                            image, [], seq, request, received, self.stream, epoch
                        )
                        self.preview.put((image, preview_data, [], "inference_delayed"))
                        continue
                    self.last_slow_stage = ""
                    self.results.put((image, data, hands, faces))
        except Exception as exc:
            self.error = "视觉异常 " + str(exc)


class Desktop:
    def __init__(self, config, folder, source="sim", robot_endpoint=None):
        self.cfg = config
        self.robot_endpoint = robot_endpoint
        self.hand_only = bool(config["control"].get("hand_only", True))
        self.robot_simulated = not robot_endpoint
        self.origin = ms()
        self.journal = Journal(folder, config, self.robot_simulated)
        self.now = 0
        self.events = SimpleQueue()
        self.recent = deque(maxlen=8)
        self.tracking_invalidated = None
        self._diag_attempts = 0
        self._diag_reconnects = 0
        self._pipeline_sig = None
        self._pipeline_at = -10001
        self.times = deque()
        self.last_cmd = self.response = self.reason = ""
        self.output = None
        self.dog = VirtualDog(self.emit, config["control"]["motion_ms"]) if self.robot_simulated else None
        if self.robot_simulated:
            self.link = SimLink(self.dog, self.emit)
        elif str(robot_endpoint).strip().lower() == "auto":
            from .robot import AutoWavegoLink

            self.link = AutoWavegoLink(self.emit)
        else:
            self.link = WavegoLink(self.emit, robot_endpoint)
        self.pc = Supervisor(
            config,
            self.link,
            self.emit,
            arm_gestures=bool(config["control"].get("arm_gestures", True)),
        )
        self.pc.gimbal.fixed_view = True
        self.heartbeat = None
        self.booted = False
        self.pose_name = "NEUTRAL"
        self.offset = (0, 20)
        self.image = None
        self.display = None
        self.display_seq = -1
        self.preview_only = False
        self.preview_reason = ""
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
        if event == "tracking_invalidated":
            self.tracking_invalidated = dict(data)

    def switch(self, source, start_frame=0):
        self.hand_only = bool(self.cfg["control"].get("hand_only", True)) and source != "sim"
        self.stream = Source(
            source,
            self.pc.stream,
            self.clock,
            lambda: self.pc.epoch,
            self.pc.cfg["fresh_ms"],
            start_frame,
            live_interval_ms=round(1000 / self.cfg["vision"].get("live_fps", 12)),
            hand_only=self.hand_only,
        )
        self.hand_preview = HandPreview(self.pc.cfg)
        # Hand-only mode must never depend on pose/body evidence for framing.
        self.target_tracker = HandTracker() if self.hand_only else TargetTracker()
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
        self.track_status = (
            ("手部跟随中" if self.hand_only else "等待目标")
            if self.track_enabled
            else ("手部跟随关闭" if self.hand_only else "跟随预览关闭")
        )
        self.tracking_invalidated = None
        self._diag_attempts = 0
        self._diag_reconnects = 0
        self._pipeline_sig = None
        self._pipeline_at = -10001
        self.image = None
        self.display = None
        self.display_seq = -1
        self.preview_only = False
        self.preview_reason = ""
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
                    self.track_status = "手部跟随关闭" if self.hand_only else "跟随预览关闭"
                else:
                    self.track_gimbal.hold()
                    self.target_tracker.reset()
                    if self.stream.gimbal_angles is not None:
                        self.track_gimbal.angles = [a - 90 for a in self.stream.gimbal_angles]
                    self.track_status = "等待手部入镜" if self.hand_only else "等待目标"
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
            preview_item = src.preview.take()
            if preview_item is not None:
                pimage, pdata, _phands, preason = preview_item
                if pdata["stream_id"] == pc.stream and pdata["seq"] > self.display_seq:
                    # Visual freshness is independent of control freshness.
                    # This path never supplies row["frame"], Supervisor input,
                    # command expiry, or camera-recovery evidence.
                    self.image = pimage
                    self.display = pdata
                    self.display_seq = pdata["seq"]
                    self.preview_only = True
                    self.preview_reason = preason
                    self.hands = []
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
        self.tracking_invalidated = None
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
            if data["seq"] >= self.display_seq:
                self.image = image
                self.display = data
                self.display_seq = data["seq"]
                self.preview_only = False
                self.preview_reason = ""
            src.position = pc.seq
            # Hand stability was updated before the supervisor tick.
            # Retain raw multi-person observations for the independent framing preview.
            invalidated = self.tracking_invalidated
            if invalidated:
                # A body-anchor jump was already authorised as a hand-only
                # frame. Do not let the independent framing tracker accept
                # that same geometry as its new target or send it to the
                # gimbal; wait for a fresh lock on later frames.
                self.track_candidates = []
                self.target_tracker.reset()
                self.track_target = None
                self.manual_gimbal = None
                self.track_gimbal.hold()
                self.stream.hold_gimbal()
                if self.track_enabled:
                    self.track_status = "目标跳变，等待重新锁定"
                self.emit(
                    "tracking_reset",
                    reason=invalidated.get("reason", "operator_jump"),
                    source=invalidated.get("source", ""),
                    follow_pan=self.track_gimbal.angles[0],
                    follow_tilt=self.track_gimbal.angles[1],
                    follow_state=self.track_status,
                    hardware_output=False,
                    camera_source=str(self.stream.source),
                )
            else:
                if self.hand_only:
                    # Aim only with smoothed hand landmarks.  In particular,
                    # do not read people/faces here even if a malformed or
                    # stale worker payload happens to contain them.
                    self.track_candidates = tracking_candidates(
                        [],
                        row["hands"],
                        [],
                        data["width"],
                        data["height"],
                        self.cfg["vision"]["visibility"],
                    )
                else:
                    self.track_candidates = tracking_candidates(
                        data["people"],
                        hands,
                        faces,
                        data["width"],
                        data["height"],
                        self.cfg["vision"]["visibility"],
                    )
            if self.track_enabled and not invalidated:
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
        control_age = self.now - pc.source if pc.source >= 0 else -1
        preview_age = (
            self.now - self.display["request_ms"] if self.display is not None else -1
        )
        preview_fresh_ms = self.cfg["control"].get("preview_fresh_ms", 1500)
        notice = ""
        if not self.error and src.ready:
            if src.reconnecting:
                notice = (
                    "画面延迟/重连中：Wi‑Fi 读帧中断，正在自动重连"
                    f"（第 {max(1, src.reconnect_attempts)} 次尝试）…"
                )
            elif preview_age >= preview_fresh_ms:
                # Check the age before the last slow-frame reason: once the
                # stream goes silent, the message must keep aging rather than
                # claiming forever that the previous slow frame is still being
                # updated.
                notice = f"画面延迟/重连中：{preview_age} ms 未收到新画面，正在等待新帧…"
            elif self.preview_only:
                if self.preview_reason == "link_delayed":
                    notice = (
                        f"画面延迟/重连中：Wi‑Fi 读帧 {src.read_ms} ms，"
                        f"超过 {pc.cfg['fresh_ms']} ms 控制期限；正在继续取帧。"
                    )
                else:
                    notice = (
                        f"画面延迟/重连中：推理较慢（排队 {src.queue_ms} ms + "
                        f"推理 {src.infer_ms} ms，整帧 {src.frame_ms} ms）；"
                        "只更新预览，不执行动作。"
                    )
            elif control_age >= pc.cfg["fresh_ms"]:
                notice = "画面延迟/重连中：控制暂时停用，仅显示最新画面，等待新的新鲜帧。"
        preview_state = "delayed" if notice else "ok" if preview_age >= 0 else "waiting"
        self.output = {
            "can_reset": not self.link.retries
            and pc.focus
            and pc.camera
            and pc.ui
            and pc.gimbal_ok
            and pc.source >= pc.epoch_time,
            "now": self.now,
            "state": pc.state,
            "focused": pc.focus,
            "pose": pc.last,
            "image": self.image,
            "display": self.display,
            # Hand labels are display state, not a motion grant.  Keep the
            # last observation visible while the idle camera is between
            # frames; Supervisor separately requires a fresh frame to act.
            "hands": self.hands if not self.error and not self.preview_only else [],
            # age is the visual frame age. It may safely style camera status;
            # only control_age_ms may gate authorization.
            "age": preview_age,
            "preview_age_ms": preview_age,
            "control_age_ms": control_age,
            "preview_fresh_ms": preview_fresh_ms,
            "preview_only": self.preview_only,
            "preview_reason": self.preview_reason,
            "preview_state": preview_state,
            "stream_notice": notice,
            "selected": pc.selected,
            "neutral": pc.neutral,
            "source_ms": pc.source,
            "held": pc.sample - pc.since if pc.candidate else 0,
            "action": self.dog.action if self.dog is not None else getattr(self.link, "action", "STOP"),
            "robot_simulated": self.robot_simulated,
            "robot_endpoint": getattr(self.link, "endpoint", self.robot_endpoint or ""),
            "robot_online": bool(self.link.online),
            "robot_discovering": bool(getattr(self.link, "discovering", False)),
            "one_shot": pc.one_shot or "",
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
            "raw_drops": src.raw.drops,
            "result_drops": src.results.drops,
            "preview_drops": src.preview.drops,
            "read_ms": src.read_ms,
            "queue_ms": src.queue_ms,
            "infer_ms": src.infer_ms,
            "frame_ms": src.frame_ms,
            "max_read_ms": src.max_read_ms,
            "max_infer_ms": src.max_infer_ms,
            "max_frame_ms": src.max_frame_ms,
            "link_slow": src.link_slow,
            "infer_slow": src.infer_slow,
            "link_dropped": src.link_dropped,
            "infer_dropped": src.infer_dropped,
            "slow_stage": src.last_slow_stage,
            "reconnecting": src.reconnecting,
            "reconnect_attempts": src.reconnect_attempts,
            "reconnects": src.reconnects,
            "reconnect_error": src.last_reconnect_error,
            "stream": pc.stream,
            "source": src.source,
            "ready": src.ready,
            "position": src.position,
            "total": src.total,
            "error": self.error,
            "log_error": self.journal.error,
        }
        attempts = src.reconnect_attempts - self._diag_attempts
        reconnects = src.reconnects - self._diag_reconnects
        if attempts or reconnects:
            failed = max(0, attempts - reconnects)
            if failed:
                self.emit(
                    "link_reconnect_failed",
                    failures=failed,
                    reconnect_attempts=src.reconnect_attempts,
                    reconnects=src.reconnects,
                    reason=src.last_reconnect_failure or src.last_reconnect_error,
                    trigger=src.last_reconnect_trigger,
                )
            if reconnects:
                self.emit(
                    "link_reconnected",
                    reconnect_attempts=src.reconnect_attempts,
                    reconnects=src.reconnects,
                    trigger=src.last_reconnect_trigger,
                )
            self._diag_attempts = src.reconnect_attempts
            self._diag_reconnects = src.reconnects
        pipeline_sig = (
            self.preview_only,
            self.preview_reason,
            preview_state,
            bool(notice),
            src.reconnecting,
            src.reconnects,
            src.reconnect_attempts,
            src.last_slow_stage,
            bool(self.error),
        )
        if pipeline_sig != self._pipeline_sig or self.now - self._pipeline_at >= 1000:
            self._pipeline_sig = pipeline_sig
            self._pipeline_at = self.now
            self.emit(
                "pipeline",
                preview_only=self.preview_only,
                preview_reason=self.preview_reason,
                preview_state=preview_state,
                preview_age_ms=preview_age,
                control_age_ms=control_age,
                fresh_ms=pc.cfg["fresh_ms"],
                preview_fresh_ms=preview_fresh_ms,
                stream_notice=notice,
                read_ms=src.read_ms,
                queue_ms=src.queue_ms,
                infer_ms=src.infer_ms,
                frame_ms=src.frame_ms,
                max_read_ms=src.max_read_ms,
                max_infer_ms=src.max_infer_ms,
                max_frame_ms=src.max_frame_ms,
                slow_read_ms=src.slow_read_ms,
                consecutive_slow_reads=src.consecutive_slow_reads,
                link_slow=src.link_slow,
                infer_slow=src.infer_slow,
                link_dropped=src.link_dropped,
                infer_dropped=src.infer_dropped,
                raw_drops=src.raw.drops,
                result_drops=src.results.drops,
                preview_drops=src.preview.drops,
                slow_stage=src.last_slow_stage,
                reconnecting=src.reconnecting,
                reconnect_attempts=src.reconnect_attempts,
                reconnects=src.reconnects,
                reconnect_error=src.last_reconnect_error,
                reconnect_trigger=src.last_reconnect_trigger,
                error=bool(self.error),
            )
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
