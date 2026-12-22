"""Single authority for simulated motion. All time is supplied by the caller."""

from dataclasses import replace

from .core import MOVE, REFRESH, Frame, Latest
from .gimbal import Gimbal
from .vision import Keypoints, discontinuous


class Supervisor:
    def __init__(self, config, link, emit):
        self.cfg = config["control"]
        self.vision = Keypoints(config["vision"])
        self.gimbal = Gimbal(config["gimbal"])
        self.link, self.emit = link, emit
        self.frames, self.poses = Latest(), Latest()
        self.stream = 1
        self.epoch = self.epoch_time = self.ui_time = 0
        self.seq = self.capture_id = self.source = -1
        self.state = "INIT"
        self.camera = self.ui = self.focus = self.gimbal_ok = True
        self.last = None
        self.reset_tracking()
        self.transition("PREVIEW", "self_check")

    def transition(self, state, reason):
        old, self.state = self.state, state
        self.emit("transition", previous=old, state=state, reason=reason, epoch=self.epoch)

    def reset_tracking(self):
        self.selected = self.neutral = self.candidate = self.moving = None
        self.count = 0
        self.action = "HOLD"
        self.gimbal.hold()
        self.frames.take()
        self.poses.take()

    def stop(self, reason, lock=True):
        if self.state == "STOPPED":
            return
        self.epoch += 1
        self.epoch_time = self.now
        self.reset_tracking()
        self.transition("STOPPED" if lock else "TRACKING", reason)
        self.link.stop(self.now)

    def arm(self, manual=False):
        if self.link.retries or not self.link.online:
            self.emit("reject", reason="link_not_ready")
            return
        error = self.link.issue(self.now, "ARM", "HOLD")
        if error or not self.link.session:
            self.stop(error or "arm_failed")
            return
        self.ready = self.now
        self.transition("MANUAL" if manual else "READY", "manual_arm" if manual else "enabled")

    def observe(self, data, hands=()):
        # A delayed callback retains its source epoch, never a new grant.
        f = Frame(**{"epoch": self.epoch, **data})
        if (
            any(
                type(n) is not int or n < 0
                for n in (
                    f.stream_id,
                    f.epoch,
                    f.seq,
                    f.capture_id,
                    f.request_ms,
                    f.received_ms,
                    f.width,
                    f.height,
                )
            )
            or not f.width
            or not f.height
        ):
            self.stop("frame_metadata")
            return None
        if f.stream_id != self.stream or f.epoch != self.epoch or f.request_ms < self.epoch_time:
            self.emit("reject", reason="obsolete", rejected_seq=f.seq)
            return None
        if not self.camera:
            self.emit("reject", reason="disconnected")
            return None
        if (
            not (0 <= f.request_ms <= f.received_ms <= self.now)
            or self.now - f.request_ms >= self.cfg["fresh_ms"]
        ):
            self.emit("reject", reason="stale")
            self.camera = False
            self.stop("stale")
            return None
        if f.seq <= self.seq or f.capture_id <= self.capture_id or f.request_ms <= self.source:
            self.emit("reject", reason="frame_order", rejected_seq=f.seq)
            self.camera = False
            self.stop("frame_order")
            return None
        self.frames.put(f)
        self.poses.put(self.vision.infer(self.frames.take(), self.now))
        pose = self.poses.take()
        stable_pointing = any(
            h.get("stable") and h.get("gesture") == "Pointing_Up"
            for h in hands
        )
        if stable_pointing and not pose.error:
            pose = replace(pose, gesture="FORWARD")
            self.emit("hand_action", gesture="Pointing_Up", action="FORWARD")
        if pose.done_ms - f.request_ms >= self.cfg["fresh_ms"]:
            self.stop("inference_timeout")
            return None
        self.seq, self.capture_id, self.source = f.seq, f.capture_id, f.request_ms
        previous, self.last = self.last, pose
        self.emit(
            "pose",
            seq=f.seq,
            gesture=pose.gesture,
            error=pose.error,
            age_ms=self.now - self.source,
            center=pose.center,
        )
        if pose.gesture == "STOP":
            self.stop("gesture_stop")
            return None
        if pose.error:
            self.selected = None
            if self.state not in ("PREVIEW", "STOPPED", "MANUAL"):
                self.stop(pose.error)
            return None
        if self.state in ("STOPPED", "MANUAL"):
            return pose
        if (
            previous
            and not previous.error
            and (self.selected is not None or self.state != "PREVIEW")
            and discontinuous(previous, pose, self.vision.cfg)
        ):
            self.stop("operator_jump")
            return None
        if self.state == "MOVING":
            if previous.frame.content_id != f.content_id:
                self.same_since = self.source
            if self.source - self.same_since >= 300:
                self.camera = False
                self.stop("frozen_image")
                return None
        return pose

    def gesture(self, p, events):
        t, g, c = self.source, p.gesture, self.cfg
        if self.state == "PREVIEW":
            if "select" in events:
                self.selected = t
            if self.selected is None or t - self.selected < c["lock_ms"]:
                return
            self.transition("TRACKING", "locked")
        limited = self.gimbal.update(p)
        self.emit("setpoint", pan_set=self.gimbal.angles[0], tilt_set=self.gimbal.angles[1])
        if limited:
            self.stop("gimbal_limit")
            return
        if self.state == "TRACKING":
            if g != "NEUTRAL":
                self.neutral = None
            elif self.neutral is None:
                self.neutral = t
            return
        if self.state == "MOVING":
            if g != self.action:
                self.stop("gesture_changed", lock=False)
            return
        if self.state != "READY" or self.now - self.ready >= c["ready_ms"]:
            return
        if g not in MOVE:
            self.candidate = None
            self.count = 0
            return
        if self.candidate != g or t - self.sample > c["max_gap_ms"]:
            self.candidate, self.since, self.count = g, t, 0
        self.sample = t
        self.count += 1
        self.emit("candidate", gesture=g, held_ms=t - self.since, samples=self.count)
        if t - self.since >= c["confirm_ms"] and self.count >= c["min_samples"]:
            self.action, self.moving, self.same_since = g, self.now, t
            self.transition("MOVING", "held")

    def tick(self, now, row):
        self.now = now
        c = self.cfg
        events = set(row.get("events", []))
        # Deadline fences run before any callback or new sample at this instant.
        fault = self.link.tick(now)
        if now - self.ui_time > c["heartbeat_ms"]:
            fault = "ui_timeout"
        if self.ui:
            self.ui_time = now
        if (
            self.state in ("TRACKING", "READY", "MOVING") or self.selected is not None
        ) and now - self.source >= c["fresh_ms"]:
            fault = "source_timeout"
            self.camera = False
        if "disconnect" in events or "jpeg_truncated" in events:
            self.camera = False
            fault = "jpeg_truncated" if "jpeg_truncated" in events else "camera_disconnect"
        if "reconnect" in events:
            if self.state != "STOPPED":
                self.stop(fault or "reconnect")
            self.stream += 1
            self.seq = self.capture_id = self.source = -1
            self.last = None
            self.camera = True
            self.reset_tracking()
            self.emit("new_stream", stream_id=self.stream)
        if "blur" in events:
            self.focus = False
        if "focus" in events:
            self.focus = True
        if "gimbal_error" in events:
            self.gimbal_ok = False
        if "gimbal_ok" in events:
            self.gimbal_ok = True
        priority = next(
            (
                e
                for e in (
                    "physical_stop",
                    "stop",
                    "exit",
                    "blur",
                    "ui_timeout",
                    "gimbal_error",
                    "takeover",
                )
                if e in events
            ),
            None,
        )
        if priority or fault:
            self.stop(priority or fault)
            return
        initial = self.state
        pose = self.observe(row["frame"], row.get("hands", [])) if "frame" in row else None
        if self.state == "STOPPED":
            healthy = (
                self.ui
                and self.focus
                and self.camera
                and self.gimbal_ok
                and self.link.online
                and not self.link.retries
                and self.last
                and not self.last.error
                and self.last.gesture != "STOP"
                and now - self.source < c["fresh_ms"]
                and self.source >= self.epoch_time
            )
            if initial == "STOPPED" and "reset" in events and healthy:
                self.reset_tracking()
                self.transition("PREVIEW", "reset")
                if "manual_arm" in events:
                    self.arm(manual=True)
            return
        if self.state == "MANUAL":
            press = row.get("press")  # sampled each control tick, release on missing input
            if "manual_exit" in events or (self.moving is not None and press != self.action):
                self.stop("manual_release")
                return
            if press in MOVE and self.moving is None:
                self.action, self.moving = press, now
        elif pose:
            self.gesture(pose, events)
        if (
            self.state == "TRACKING"
            and "enable" in events
            and self.neutral is not None
            and self.source - self.neutral >= c["neutral_ms"]
        ):
            self.arm()
        if self.state not in ("MANUAL", "MOVING", "READY"):
            return
        if self.moving is not None and now - self.moving >= c["motion_ms"]:
            self.stop("motion_limit", lock=self.state == "MANUAL")
        elif self.moving is None and now - self.ready >= c["ready_ms"]:
            self.stop("ready_timeout", lock=self.state == "MANUAL")
        elif self.link.pending is None and now - self.link.sent >= REFRESH:
            expiry = now + REFRESH if self.state == "MANUAL" else self.source + c["fresh_ms"]
            if self.moving is not None:
                expiry = min(expiry, self.moving + c["motion_ms"])
            error = self.link.issue(now, "UPDATE", self.action, expiry)
            if error:
                self.stop(error)
