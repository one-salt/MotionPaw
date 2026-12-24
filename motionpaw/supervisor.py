"""Single authority for simulated motion. All time is supplied by the caller."""

from dataclasses import replace

from .core import MOVE, REFRESH, Frame, Latest
from .gimbal import Gimbal
from .vision import Keypoints, discontinuous


FINGER_ACTIONS = {1: "FORWARD", 2: "LEFT", 3: "RIGHT", 4: "BACKWARD"}
ONE_SHOT_HANDS = {"Closed_Fist": "HANDSHAKE", "Thumb_Up": "JUMP"}

# These are transient availability hiccups (camera or UI heartbeat), not a
# hardware failure or an operator stop.  They still cause an immediate STOP,
# but once fresh observations and a live UI heartbeat are flowing again the
# session returns to unarmed PREVIEW instead of waiting for "人工复位".
RECOVERABLE_STOPS = frozenset(
    {
        "source_timeout",
        "stale",
        "inference_timeout",
        "ui_timeout",
        "robot_timeout",
        "camera_disconnect",
        "jpeg_truncated",
    }
)


def ready_finger_count(hand):
    """Return the debounced command count, or None when this frame may not move.

    ``HandPreview`` supplies ``finger_command``: the first valid count is
    immediate, while a direction change waits for a short majority/dwell.
    Hand dictionaries from simulations or older recordings do not have that
    key; they keep the legacy ready/stable behavior.
    """
    if "finger_command" in hand:
        count = hand["finger_command"]
        return count if count in FINGER_ACTIONS else None
    if not hand.get("finger_ready", hand.get("finger_stable", False)):
        return None
    count = hand.get("finger_count")
    return count if count in FINGER_ACTIONS else None


def ready_fingers(hands):
    """Hands carrying an actionable, already-debounced finger command."""
    return [h for h in hands if ready_finger_count(h) is not None]


class Supervisor:
    def __init__(self, config, link, emit, *, arm_gestures=True):
        self.cfg = config["control"]
        self.arm_gestures = arm_gestures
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
        self.special_seen = None
        self.special_absent_since = None
        self.one_shot = None
        self.reset_tracking()
        self.transition("PREVIEW", "self_check")

    def transition(self, state, reason):
        old, self.state = self.state, state
        self.emit("transition", previous=old, state=state, reason=reason, epoch=self.epoch)

    def reset_tracking(self):
        self.selected = self.neutral = self.candidate = self.moving = None
        self.count = 0
        self.action = "HOLD"
        # Which signal actually authorized the current MOVING command.  Body
        # geometry may invalidate a body-held action, but must not reinterpret
        # a hand action as a request to stop it.
        self.action_authority = None
        self.hand_mode = False
        self.hand_request = -1
        self.reset_request = -1
        self.hand_hold_action = None
        self.hand_hold_until = 0
        self.stop_reason = None
        self.gimbal.hold()
        self.frames.take()
        self.poses.take()

    def stop(self, reason, lock=True):
        if self.state == "STOPPED":
            # An explicit/non-recoverable stop must win even when the session
            # is already stopped waiting for the camera to recover.
            if reason not in RECOVERABLE_STOPS:
                self.stop_reason = reason
            return
        self.epoch += 1
        self.epoch_time = self.now
        self.reset_tracking()
        self.stop_reason = reason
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

    def special_hand_action(self, now, hands):
        """Fire WAVEGO's one-shot gestures once per deliberate hand pose.

        These are not drive commands and never create a MOVING state.  The
        firmware blocks its /js handler while shaking hands or jumping, so the
        link sends them asynchronously and normal T=111 updates stay paused
        until the link reports completion.
        """
        labels = [
            h.get("gesture")
            for h in hands
            if isinstance(h, dict)
            and h.get("gesture") in (*ONE_SHOT_HANDS, "Thumb_Down")
        ]
        label = None
        if "Thumb_Down" in labels:
            label = "Thumb_Down"
        elif len(labels) == 1:
            label = labels[0]
        if label is not None:
            changed = label != self.special_seen
            self.special_seen = label
            self.special_absent_since = None
        else:
            changed = False
            if self.special_seen is not None:
                if self.special_absent_since is None:
                    self.special_absent_since = now
                if now - self.special_absent_since >= self.cfg["confirm_ms"]:
                    self.special_seen = None
                    self.special_absent_since = None
        if label == "Thumb_Down":
            if changed or self.state != "STOPPED":
                self.stop("thumb_down")
            return True
        if label is None or not changed:
            return False
        if self.state not in ("PREVIEW", "TRACKING"):
            return False
        if not self.focus or not self.link.online or self.link.retries:
            return False
        action = ONE_SHOT_HANDS[label]
        if self.one_shot is not None or getattr(self.link, "special_pending", False):
            return False
        if not getattr(self.link, "can_special", False):
            self.emit("reject", reason="unsupported_action", action=action)
            return False
        error = self.link.start_special(now, action)
        if error:
            self.emit("reject", reason=error, action=action)
            return False
        self.one_shot = action
        self.emit("hand_action", gesture=label, action=action, source="one_shot")
        return False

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
            # A single late frame during startup or an idle preview is a
            # display hiccup, not a dead camera. Drop it without latching the
            # whole session STOPPED; once armed/tracking, keep the hard stop.
            if self.state not in ("PREVIEW", "STOPPED") or self.selected is not None:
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
        if not self.arm_gestures:
            # Keep the body landmarks for tracker/display only. Arm poses must
            # not authorize, redirect, or veto a hand-triggered robot action.
            pose = replace(pose, gesture="NEUTRAL")
        if self.special_hand_action(self.now, hands):
            return None
        active_fingers = ready_fingers(hands)
        if len(active_fingers) == 1 and not pose.error:
            count = ready_finger_count(active_fingers[0])
            action = FINGER_ACTIONS[count]
            pose = replace(pose, gesture=action)
            self.hand_hold_action = action
            self.hand_hold_until = self.now + self.cfg.get("hand_hold_ms", 1000)
            self.emit("hand_action", gesture=f"{count}_fingers", fingers=count, action=action)
        elif len(active_fingers) == 1 and pose.error in (
            "target_lost",
            "keypoints",
            "too_small",
        ):
            # Hand control can operate when the upper body is outside the
            # frame. Use the optical center for the gimbal input and keep the
            # explicit hand authorization requirement in the control loop.
            count = ready_finger_count(active_fingers[0])
            action = FINGER_ACTIONS[count]
            pose = replace(
                pose,
                done_ms=self.now,
                gesture=action,
                center=(f.width / 2, f.height * 0.45),
                span=max(1.0, f.width * 0.2),
                error="",
            )
            self.hand_hold_action = action
            self.hand_hold_until = self.now + self.cfg.get("hand_hold_ms", 1000)
            self.emit(
                "hand_action",
                gesture=f"{count}_fingers",
                fingers=count,
                action=action,
                source="hand_only",
            )
        elif (
            self.hand_mode
            and self.hand_hold_action in MOVE
            and self.now <= self.hand_hold_until
            and pose.gesture != "STOP"
            and (pose.error or pose.gesture not in MOVE)
        ):
            pose = replace(
                pose,
                done_ms=self.now,
                gesture=self.hand_hold_action,
                center=(f.width / 2, f.height * 0.45),
                span=max(1.0, f.width * 0.2),
                error="",
            )
            self.emit(
                "hand_hold",
                action=self.hand_hold_action,
                remaining_ms=self.hand_hold_until - self.now,
            )
        stable_pointing = any(
            h.get("stable") and h.get("gesture") == "Pointing_Up"
            for h in hands
        )
        if not active_fingers and stable_pointing and not pose.error:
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
            # STOP is a safety command only when someone has actually claimed
            # control or motion is authorized.  An unselected PREVIEW is just
            # camera preview; a stray open-palm classification there must not
            # latch the whole session until the user discovers "reset".  Once
            # selected/authorized, or already STOPPED, keep the original STOP
            # path (repeating it while stopped is harmless and idempotent).
            if self.state == "PREVIEW" and self.selected is None:
                return None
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
            hand_takes_over = (
                self.state == "TRACKING"
                and self.hand_request >= 0
                and pose.gesture in MOVE
            )
            if (
                self.state == "MOVING" and self.action_authority == "hand"
            ) or hand_takes_over:
                # The arm/body is only a display anchor while the fingers are
                # driving, including the first ready finger frame that arms
                # and starts motion in this same tick.  Invalidating the body
                # anchor must not turn that hand action into a stop; explicit
                # STOP, lost hand evidence, link faults and timeouts still
                # follow the normal hard-stop paths.
                self.selected = self.neutral = self.candidate = None
                self.count = 0
                self.last = None
                self.gimbal.hold()
                self.emit("tracking_invalidated", reason="operator_jump", source="hand")
                return pose
            self.stop("operator_jump")
            return None
        if self.state == "MOVING":
            if previous is None or previous.frame.content_id != f.content_id:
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
            # Hand control is direct manipulation once the short debounce in
            # HandPreview has confirmed a different finger command. A single
            # conflicting frame never reaches this branch. Hardware links
            # (WavegoLink) replace T=111 atomically; the strict simulated
            # device reports invalid_ack and the normal failure path stops it.
            if g != self.action:
                if self.hand_mode and g in MOVE and getattr(self.link, "can_retarget_action", False):
                    self.action, self.moving, self.same_since = g, self.now, t
                    self.emit("hand_action_changed", action=g)
                    return
                self.stop("gesture_changed", lock=False)
            return
        if self.state == "READY" and self.hand_mode and g in MOVE:
            # The first ready hand frame both arms the link and starts motion.
            # In particular, do not wait for ready_ms or confirm_ms here.
            self.action, self.moving, self.same_since = g, self.now, t
            self.action_authority = "hand"
            self.transition("MOVING", "hand_immediate")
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
            self.action_authority = "body"
            self.transition("MOVING", "held")

    def tick(self, now, row):
        self.now = now
        c = self.cfg
        events = set(row.get("events", []))
        # Deadline fences run before any callback or new sample at this instant.
        fault = self.link.tick(now)
        if self.one_shot is not None and not getattr(self.link, "special_pending", False):
            self.one_shot = None
        if now - self.ui_time > c["heartbeat_ms"]:
            fault = "ui_timeout"
        if self.ui:
            self.ui_time = now
        if (
            self.state in ("TRACKING", "READY", "MOVING") or self.selected is not None
        ) and now - self.source >= c["fresh_ms"]:
            fault = "source_timeout"
        if "disconnect" in events or "jpeg_truncated" in events:
            self.camera = False
            fault = "jpeg_truncated" if "jpeg_truncated" in events else "camera_disconnect"
        if "reconnect" in events:
            # reset_tracking() clears stop_reason.  Keep the reason of an
            # already-stopped session so a reconnect can still qualify for
            # automatic recovery; otherwise it would lose the cause and stay
            # locked until a manual reset.
            stopped_reason = self.stop_reason if self.state == "STOPPED" else None
            if self.state != "STOPPED":
                self.stop(fault or "reconnect")
            self.stream += 1
            self.seq = self.capture_id = self.source = -1
            self.last = None
            self.camera = True
            self.reset_tracking()
            self.stop_reason = stopped_reason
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
                # Before authorization an unfocused preview has no motion to
                # stop. Latch STOP only after an operator was selected or the
                # control was armed; otherwise merely lose the display focus.
                and (e != "blur" or self.state not in ("PREVIEW", "STOPPED"))
            ),
            None,
        )
        if priority or fault:
            self.stop(priority or fault)
            return
        # A click normally lands between two camera frames.  Keep an explicit
        # request briefly so it is evaluated on the next fresh observation
        # instead of disappearing on a tick that has no new frame.  A request
        # never authorizes motion by itself: the hand gesture and every arm /
        # timeout check still have to pass in the normal control path.
        if self.hand_request >= 0 and now - self.hand_request > c["hand_hold_ms"]:
            self.hand_request = -1
        if self.reset_request >= 0 and now - self.reset_request > c["hand_hold_ms"]:
            self.reset_request = -1
        # Hand control is opt-out: a single fresh, confirmed finger command is
        # the default authorization request. The first count needs no stability
        # wait; direction changes have already passed HandPreview's debounce.
        # Keep the explicit ``hand_enable`` event for scripted control.
        stable_hand = len(ready_fingers(row.get("hands", []))) == 1
        auto_hand = bool(
            c.get("hand_auto", True)
            and self.state in ("PREVIEW", "TRACKING")
            and self.focus
            and self.link.online
            and not self.link.retries
            and self.one_shot is None
            and stable_hand
        )
        if self.state in ("PREVIEW", "TRACKING") and self.focus and ("hand_enable" in events or auto_hand):
            self.hand_request = now
        if self.state == "STOPPED" and "reset" in events:
            self.reset_request = now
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
                and now - self.source < c["fresh_ms"]
                and self.source >= self.epoch_time
            )
            manual = self.reset_request >= 0
            recovered = self.stop_reason in RECOVERABLE_STOPS
            if initial == "STOPPED" and healthy and (manual or recovered):
                reason = "reset" if manual else "source_recovered"
                self.reset_tracking()
                self.transition("PREVIEW", reason)
                if manual and "manual_arm" in events:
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
            hand_requested = self.hand_request >= 0
            self.hand_request = -1
            if hand_requested and pose.gesture in MOVE:
                self.hand_mode = True
                self.arm()
            elif hand_requested:
                self.emit("reject", reason="hand_not_stable")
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
        elif self.link.pending is None and (
            now - self.link.sent >= REFRESH
            or (self.state == "MOVING" and self.moving == now)
        ):
            expiry = now + REFRESH if self.state == "MANUAL" else self.source + c["fresh_ms"]
            if self.moving is not None:
                expiry = min(expiry, self.moving + c["motion_ms"])
            error = self.link.issue(now, "UPDATE", self.action, expiry)
            if error:
                self.stop(error)
