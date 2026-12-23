"""Follow-up checks for proactive Wi-Fi recovery and tracking isolation."""

import json
import threading
import time

from motionpaw.runtime import Source
from motionpaw.samples import frame
import motionpaw.runtime as runtime

from test_resilience_recovery import RecordingSimulation, _passive_desktop, drive, image


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


class _Socket:
    def __init__(self, delay=0.0, picture=11, reads_until_ok=None):
        self.gimbal_angles = (105, 75)
        self.requested_gimbal = self.gimbal_angles
        self.delay = delay
        self.picture = picture
        self.reads = 0
        self.reads_until_ok = reads_until_ok
        self.released = False

    def get(self, _prop):
        return 0.0

    def set_gimbal(self, pan, tilt):
        self.requested_gimbal = (pan, tilt)
        self.gimbal_angles = self.requested_gimbal

    def read(self):
        self.reads += 1
        if self.delay:
            time.sleep(self.delay)
        if self.reads_until_ok is not None and self.reads > self.reads_until_ok:
            raise TimeoutError("simulated timeout")
        return True, image(self.picture)

    def release(self):
        self.released = True


def test_two_consecutive_slow_reads_replace_the_socket(monkeypatch):
    """A pair of ~20 ms reads is below the hard deadline but upgrades to reconnect."""
    slow = _Socket(delay=0.022, picture=21)
    fresh = _Socket(picture=22)
    opened = []
    source = None

    def fake_open(_source):
        opened.append(source.reconnect_attempts)
        return slow if len(opened) == 1 else fresh

    monkeypatch.setattr(runtime, "open_source", fake_open)
    source = Source("sim", 1, lambda: int(time.monotonic() * 1000), lambda: 1, 300)
    source.source = "openmv:tcp:127.0.0.1:8081"
    source.live_interval_ms = 40
    # Shorten only the test threshold. Production keeps max(800, 2*limit).
    source.slow_read_ms = 15
    worker = threading.Thread(target=source.capture, daemon=True)
    worker.start()
    try:
        assert _wait_for(lambda: source.reconnects == 1 and fresh.reads >= 2)
    finally:
        source.close()
        worker.join(timeout=3)

    assert not worker.is_alive()
    assert slow.released is True
    assert slow.reads == 2
    assert fresh.reads >= 2
    assert opened == [0, 1]
    assert source.error == ""
    assert (source.reconnect_attempts, source.reconnects) == (1, 1)
    assert source.last_reconnect_trigger == "连续两帧读帧过慢，主动重连"
    assert source.consecutive_slow_reads == 0
    assert fresh.requested_gimbal == (105, 75)


def test_tracking_hand_takeover_with_body_jump_does_not_get_vetoed():
    rows = []
    for t in range(0, 2000, 20):
        row = {"ms": t, "frame": frame(t, "NEUTRAL")}
        if t == 0:
            row["events"] = ["select"]
        if t >= 1600:
            row["hands"] = [{"finger_count": 2, "finger_ready": True}]
        if t == 1600:
            row["frame"] = frame(t, "NEUTRAL", dx=60)
        rows.append(row)
    sim = RecordingSimulation(arm_gestures=False)
    drive(sim, rows)

    assert sim.invalidations
    assert sim.invalidations[0]["ms"] == 1600
    assert sim.invalidations[0]["state"] == "TRACKING"
    invalidated = [
        event for event in sim.log if event["event"] == "tracking_invalidated"
    ]
    assert invalidated and invalidated[0]["source"] == "hand"
    assert sim.pc.state == "MOVING"
    assert sim.pc.action == "LEFT"
    assert sim.pc.action_authority == "hand"
    assert [e for e in sim.log if e["event"] == "device_start"][0]["action"] == "LEFT"


def test_real_timeout_still_replaces_socket(monkeypatch):
    """The hard timeout must still enter the same fresh-socket recovery path."""
    timed_out = _Socket(reads_until_ok=1, picture=31)
    fresh = _Socket(picture=32)
    opened = []
    source = None

    def fake_open(_source):
        opened.append(source.reconnect_attempts)
        return timed_out if len(opened) == 1 else fresh

    monkeypatch.setattr(runtime, "open_source", fake_open)
    source = Source("sim", 1, lambda: int(time.monotonic() * 1000), lambda: 1, 300)
    source.source = "openmv:tcp:127.0.0.1:8081"
    source.live_interval_ms = 40
    worker = threading.Thread(target=source.capture, daemon=True)
    worker.start()
    try:
        assert _wait_for(lambda: source.reconnects == 1 and fresh.reads >= 2)
    finally:
        source.close()
        worker.join(timeout=3)

    assert not worker.is_alive()
    assert opened == [0, 1]
    assert timed_out.released is True
    assert source.error == ""
    assert source.last_reconnect_trigger == "simulated timeout"
    assert fresh.requested_gimbal == (105, 75)


def test_tracking_invalidated_frame_does_not_steer_follow_gimbal(monkeypatch, tmp_path):
    desktop = _passive_desktop(monkeypatch, tmp_path)
    pc = desktop.pc
    stream = desktop.stream
    try:
        first = frame(1000, "NEUTRAL", stream=1) | {"epoch": pc.epoch}
        stream.results.put((image(1), first, [], []))
        desktop.now = 1000
        assert desktop.tick() is False
        assert pc.state == "PREVIEW"

        class Tracker:
            locked = True

            def __init__(self):
                self.resets = 0

            def reset(self):
                self.resets += 1

        tracker = Tracker()
        desktop.target_tracker = tracker
        desktop.track_enabled = True
        desktop.track_target = object()
        desktop.track_status = "目标已锁定"
        desktop.manual_gimbal = (4, 5)
        desktop.track_gimbal.angles = [12, 18]
        stream.set_gimbal(7, 8)
        original_tick = pc.tick

        def tick_with_invalidation(now, row):
            original_tick(now, row)
            desktop.emit("tracking_invalidated", reason="operator_jump", source="hand")
            # The invalidation is emitted during the accepted frame's tick;
            # this keeps the accepted-frame predicate true for cleanup.
            pc.seq = row["frame"]["seq"]

        monkeypatch.setattr(pc, "tick", tick_with_invalidation)
        second = frame(1100, "NEUTRAL", stream=1) | {"epoch": pc.epoch}
        stream.results.put((image(2), second, [], []))
        desktop.now = 1100
        assert desktop.tick() is False

        assert tracker.resets == 1
        assert desktop.track_target is None
        assert desktop.track_candidates == []
        assert desktop.manual_gimbal is None
        assert desktop.track_gimbal.active == [False, False]
        assert desktop.track_gimbal.errors == [None, None]
        assert desktop.track_gimbal.previous is None
        assert stream.gimbal_target is None
        assert stream.gimbal_hold is True
        assert desktop.track_status == "目标跳变，等待重新锁定"
    finally:
        desktop.close()

    events = [
        json.loads(line)
        for line in (desktop.journal.folder / "events.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    resets = [event for event in events if event["event"] == "tracking_reset"]
    assert resets
    assert resets[-1]["reason"] == "operator_jump"
    assert resets[-1]["hardware_output"] is False
    assert not [
        event
        for event in events
        if event["event"] == "tracking" and event["ms"] == 1100
    ]
    pipelines = [event for event in events if event["event"] == "pipeline"]
    assert pipelines
    for field in (
        "preview_only",
        "control_age_ms",
        "read_ms",
        "max_read_ms",
        "infer_ms",
        "frame_ms",
        "link_dropped",
        "infer_dropped",
        "reconnect_attempts",
        "reconnects",
        "slow_stage",
    ):
        assert field in pipelines[-1]
