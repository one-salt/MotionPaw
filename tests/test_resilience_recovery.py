"""Regression tests for hand-authority tracking, slow links and preview-only frames."""

import inspect
import threading
import time

import numpy as np
import pytest

import motionpaw.runtime as runtime
from motionpaw.core import ROOT, TICK, settings
from motionpaw.media import frame_data, open_source
from motionpaw.openmv import OpenMVNetworkCapture
from motionpaw.runtime import Desktop, Source
from motionpaw.samples import baseline, frame
from motionpaw.simulation import Simulation

# Reuse the existing simulation / Wi-Fi helpers instead of duplicating them.
from test_control import reasons
from test_openmv_wifi import MAGIC_JPEG_GIMBAL, FakeTcpCamera, jpeg_frame, reply

READY_HAND = {"finger_count": 1, "finger_ready": True}


def image(fill):
    return np.full((240, 320, 3), fill, dtype=np.uint8)


def poll(slot, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        item = slot.take()
        if item is not None:
            return item
        time.sleep(0.005)
    return None


class RecordingSimulation(Simulation):
    """Keep the pre-event control state that the plain JSON log does not carry."""

    def __init__(self, *args, **kwargs):
        self.moving_authorities = []
        self.invalidations = []
        self.stop_reasons = []
        super().__init__(*args, **kwargs)

    def emit(self, event, **data):
        pc = getattr(self, "pc", None)
        if event == "transition" and data.get("state") == "MOVING" and pc is not None:
            self.moving_authorities.append(pc.action_authority)
        if event == "transition" and data.get("state") == "STOPPED" and pc is not None:
            # Snapshot now: Simulation.run's teardown stop("exit") overwrites
            # stop_reason after the real stop transition has already fired.
            self.stop_reasons.append((self.clock.ms, pc.stop_reason))
        if event == "tracking_invalidated" and pc is not None:
            self.invalidations.append(
                {
                    "ms": self.clock.ms,
                    "state": pc.state,
                    "authority": pc.action_authority,
                    "action": pc.action,
                    "moving": pc.moving,
                    "selected": pc.selected,
                    "neutral": pc.neutral,
                    "candidate": pc.candidate,
                    "last": pc.last,
                }
            )
        super().emit(event, **data)


def drive(sim, rows):
    """Replay rows like Simulation.run but without its synthetic exit STOP."""
    timeline = {row["ms"]: row for row in rows}
    last = rows[-1]["ms"]
    for now in sim.clock.until(last):
        sim.dog.tick(now)
        sim.link.deliver_late(now)
        if not sim.alive or now % TICK:
            continue
        row = timeline.get(now, {})
        if row:
            sim.emit("input", row=row)
        sim.inject(row)
        if sim.alive:
            sim.pc.tick(now, row)
    return sim


def hand_rows():
    """Fingers stand still while the body anchor jumps 60px at 100ms."""
    return [
        {"ms": 0, "frame": frame(0, "FORWARD"), "hands": [dict(READY_HAND)]},
        {"ms": 100, "frame": frame(100, "FORWARD", dx=60), "hands": [dict(READY_HAND)]},
        {"ms": 200, "frame": frame(200, "FORWARD", dx=60), "hands": [dict(READY_HAND)]},
        {"ms": 300, "frame": frame(300, "FORWARD", dx=60), "hands": [dict(READY_HAND)]},
    ]


def test_hand_authorized_moving_survives_large_body_anchor_jump():
    sim = RecordingSimulation()
    drive(sim, hand_rows())
    pc = sim.pc

    # READY -> MOVING happened immediately on the ready finger, not via the
    # body confirm path; selected stays None because arm() bypasses the lock.
    assert sim.moving_authorities == ["hand"]
    assert pc.state == "MOVING"
    assert pc.action_authority == "hand"
    assert pc.action == "FORWARD"
    assert pc.selected is None and pc.neutral is None and pc.candidate is None

    # The 60px body-anchor jump invalidated tracking without stopping motion.
    invalidated = [e for e in sim.log if e["event"] == "tracking_invalidated"]
    assert [(e["ms"], e["state"], e["reason"], e["source"]) for e in invalidated] == [
        (100, "MOVING", "operator_jump", "hand")
    ]
    assert len(sim.invalidations) == 1
    assert sim.invalidations[0] == {
        "ms": 100,
        "state": "MOVING",
        "authority": "hand",
        "action": "FORWARD",
        "moving": 0,
        "selected": None,
        "neutral": None,
        "candidate": None,
        "last": None,
    }

    # Still MOVING afterwards: no transition at or after the jump, no STOP,
    # no device_zero/end, and nothing reached the motion limit.
    assert [e for e in sim.log if e["event"] == "transition" and e["ms"] >= 100] == []
    assert [e for e in sim.log if e["event"] in ("device_zero", "end")] == []
    assert [e for e in sim.log if e["event"] == "command" and e["action"] == "STOP"] == []
    assert [
        e
        for e in sim.log
        if e["event"] == "transition"
        and e["reason"] in ("operator_jump", "gesture_stop", "motion_limit", "frozen_image")
    ] == []
    assert [(e["ms"], e["action"]) for e in sim.log if e["event"] == "device_start"] == [
        (0, "FORWARD")
    ]
    assert sim.pc.state == "MOVING"
    assert sim.pc.stop_reason is None
    assert sim.stop_reasons == []
    assert sim.dog.action == "FORWARD"
    assert sim.dog.session


def test_body_authorized_moving_still_stops_on_operator_jump():
    rows = baseline(2100) + [{"ms": 2200, "frame": frame(2200, dx=55)}]
    sim = RecordingSimulation()
    log = sim.run(rows)

    assert sim.moving_authorities == ["body"]
    assert sim.invalidations == []
    assert [e for e in log if e["event"] == "tracking_invalidated"] == []
    transitions = [(e["ms"], e["state"], e["reason"]) for e in log if e["event"] == "transition"]
    assert transitions[-2:] == [
        (2100, "MOVING", "held"),
        (2200, "STOPPED", "operator_jump"),
    ]
    # Existing helper in tests/test_control.py: same jump still stops.
    assert reasons(rows)[-1] == "operator_jump"
    assert [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"] == [
        (2100, "FORWARD")
    ]
    assert [(e["ms"], e["action"]) for e in log if e["event"] == "device_zero"] == [
        (2200, "STOP")
    ]
    assert sim.stop_reasons == [(2200, "operator_jump")]
    assert sim.pc.state == "STOPPED"
    assert sim.pc.action_authority is None
    assert sim.dog.action == "STOP"
    assert not sim.dog.session


def test_hand_authorized_moving_still_stops_on_explicit_gesture_stop():
    rows = [
        {"ms": 0, "frame": frame(0, "FORWARD"), "hands": [dict(READY_HAND)]},
        # An explicit STOP comes from the pose (no ready finger overriding it).
        {"ms": 100, "frame": frame(100, "STOP")},
    ]
    sim = RecordingSimulation()
    drive(sim, rows)

    assert sim.moving_authorities == ["hand"]
    assert sim.invalidations == []
    assert [e for e in sim.log if e["event"] == "tracking_invalidated"] == []
    transitions = [(e["ms"], e["state"], e["reason"]) for e in sim.log if e["event"] == "transition"]
    assert transitions[-2:] == [
        (0, "MOVING", "hand_immediate"),
        (100, "STOPPED", "gesture_stop"),
    ]
    assert [(e["ms"], e["action"]) for e in sim.log if e["event"] == "device_zero"] == [
        (100, "STOP")
    ]
    assert sim.pc.state == "STOPPED"
    assert sim.pc.stop_reason == "gesture_stop"
    assert sim.stop_reasons == [(100, "gesture_stop")]
    assert sim.pc.action == "HOLD"
    assert sim.pc.action_authority is None
    assert sim.dog.action == "STOP"
    assert not sim.dog.session


def test_capture_link_delay_previews_only_and_next_frame_reaches_results(monkeypatch):
    now = [1000]
    gate = threading.Event()
    done = threading.Event()
    infer_calls = []

    class FakeHandModel:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def infer(self, image, request_ms):
            infer_calls.append((image.shape, request_ms))
            return []

    class ScriptedCapture:
        gimbal_angles = (105, 75)
        requested_gimbal = (105, 75)

        def __init__(self):
            self.reads = 0
            self.released = False

        def get(self, _prop):
            return 0.0

        def set_gimbal(self, pan, tilt):
            self.requested_gimbal = (pan, tilt)
            self.gimbal_angles = self.requested_gimbal

        def read(self):
            self.reads += 1
            if self.reads == 1:
                # First capture takes 400ms: over the 300ms control limit.
                now[0] += 400
                return True, image(10)
            if self.reads == 2:
                # Hold the fresh frame until the test has observed the preview.
                assert gate.wait(3)
                now[0] += 50
                return True, image(20)
            done.wait(3)
            return True, image(30)

        def release(self):
            self.released = True

    capture = ScriptedCapture()
    monkeypatch.setattr(runtime, "open_source", lambda _source: capture)
    monkeypatch.setattr(runtime, "HandModel", FakeHandModel)
    monkeypatch.setattr(runtime, "Landmarker", FakeHandModel)

    source = Source("sim", 1, lambda: now[0], lambda: 1, 300, hand_only=True)
    source.source = "openmv:tcp:127.0.0.1:8081"
    worker = threading.Thread(target=source.process, daemon=True)
    worker.start()
    try:
        preview = poll(source.preview)
        assert preview is not None
        pimage, pdata, phands, preason = preview
        assert preason == "link_delayed"
        assert pdata["stream_id"] == 1 and pdata["seq"] == 1
        assert (pdata["request_ms"], pdata["received_ms"]) == (1000, 1400)
        assert pdata["people"] == [] and phands == []
        # A delayed frame uses only the preview lane; results stays empty.
        assert source.preview.take() is None
        assert source.raw.take() is None
        assert source.results.take() is None
        assert (source.link_slow, source.link_dropped) == (1, 1)
        assert (source.infer_slow, source.infer_dropped) == (0, 0)
        assert source.last_slow_stage == "link"
        assert (source.read_ms, source.max_read_ms) == (400, 400)
        assert source.error == ""
        assert worker.is_alive()
        # Only the warm-up reached the hand model so far.
        assert infer_calls == [((240, 320, 3), 1000)]

        gate.set()
        result = poll(source.results)
        assert result is not None
        rimage, rdata, rhands, rfaces = result
        assert rdata["seq"] == 2
        assert (rdata["request_ms"], rdata["received_ms"]) == (1400, 1450)
        assert rdata["people"] == [] and rhands == [] and rfaces == []
        assert source.results.take() is None
        assert source.preview.take() is None
        # The fresh frame is fresh again: counters do not grow and the stage
        # marker resets. The skipped frame was never inferred.
        assert (source.link_slow, source.link_dropped) == (1, 1)
        assert (source.infer_slow, source.infer_dropped) == (0, 0)
        assert source.last_slow_stage == ""
        assert (source.read_ms, source.max_read_ms) == (50, 400)
        assert (source.infer_ms, source.frame_ms) == (0, 50)
        # The hand model is keyed on the frame's request_ms (1400), which is
        # still fresh at 1450; the preview frame was never inferred.
        assert infer_calls == [((240, 320, 3), 1000), ((240, 320, 3), 1400)]
        assert source.error == ""
    finally:
        gate.set()
        source.close()
        done.set()
        worker.join(timeout=3)
        for thread in source.threads:
            thread.join(timeout=3)

    assert not worker.is_alive()
    assert all(not thread.is_alive() for thread in source.threads)
    assert capture.released is True
    assert source.error == ""


def test_inference_delay_previews_only_and_next_frame_reaches_results(monkeypatch):
    now = [0]
    infer_calls = []

    class SlowHandModel:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def infer(self, image, request_ms):
            infer_calls.append(request_ms)
            if len(infer_calls) == 2:
                # Call 1 is the warm-up; call 2 is the first real frame.
                now[0] += 250
            return []

    class NoCaptureThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            pass

    source = Source("sim", 1, lambda: now[0], lambda: 1, 200, hand_only=True)
    tasks = iter([(image(10), 1, 100, 100, 1), (image(20), 2, 400, 400, 1)])

    def take():
        try:
            task = next(tasks)
        except StopIteration:
            source.closed.set()
            return None
        now[0] = task[2]
        return task

    source.raw.take = take
    monkeypatch.setattr(runtime, "HandModel", SlowHandModel)
    monkeypatch.setattr(runtime, "Landmarker", SlowHandModel)
    monkeypatch.setattr(runtime, "Thread", NoCaptureThread)
    source.process()

    previews = []
    while True:
        item = source.preview.take()
        if item is None:
            break
        previews.append(item)
    results = []
    while True:
        item = source.results.take()
        if item is None:
            break
        results.append(item)

    assert len(previews) == 1
    pimage, pdata, phands, preason = previews[0]
    assert preason == "inference_delayed"
    assert (pdata["seq"], pdata["request_ms"], pdata["received_ms"]) == (1, 100, 100)
    assert pdata["people"] == [] and phands == []

    assert len(results) == 1
    rimage, rdata, rhands, rfaces = results[0]
    assert (rdata["seq"], rdata["request_ms"], rdata["received_ms"]) == (2, 400, 400)
    assert rdata["people"] == [] and rhands == [] and rfaces == []

    # Warm-up, the slow frame, then the fast frame: both real frames reach the
    # hand model, but only the one whose inference outlived the limit is
    # dropped to the preview lane.
    assert infer_calls == [0, 100, 400]
    assert (source.infer_slow, source.infer_dropped) == (1, 1)
    assert (source.link_slow, source.link_dropped) == (0, 0)
    assert (source.max_infer_ms, source.max_frame_ms) == (250, 250)
    assert (source.queue_ms, source.infer_ms, source.frame_ms) == (0, 0, 0)
    assert source.last_slow_stage == ""
    assert source.error == ""


def test_wifi_source_counts_reconnect_attempts_and_clears_reconnect_error(monkeypatch):
    class FakeCapture:
        def __init__(self, fail_after=None, gate=None, gate_after=None):
            self.gimbal_angles = (105, 75)
            self.requested_gimbal = self.gimbal_angles
            self.fail_after = fail_after
            self.gate = gate
            self.gate_after = gate_after
            self.reads = 0
            self.released = False

        def get(self, _prop):
            return 0.0

        def set_gimbal(self, pan, tilt):
            self.requested_gimbal = (pan, tilt)
            self.gimbal_angles = self.requested_gimbal

        def read(self):
            self.reads += 1
            if self.fail_after is not None and self.reads > self.fail_after:
                raise TimeoutError("OpenMV Wi-Fi 图像响应超时")
            if (
                self.gate is not None
                and self.gate_after is not None
                and self.reads > self.gate_after
            ):
                # Hold later frames so the collected sequence is deterministic.
                assert self.gate.wait(3)
            return True, image(30)

        def release(self):
            self.released = True

    first = FakeCapture(fail_after=1)
    release_second = threading.Event()
    second = FakeCapture(gate=release_second, gate_after=1)
    calls = []
    source = None

    def fake_open(_source):
        # Record the reconnect bookkeeping visible to open_source on each try.
        calls.append((source.reconnect_attempts, source.last_reconnect_error))
        if len(calls) == 2:
            raise OSError("simulated reconnect failure")
        return first if len(calls) == 1 else second

    monkeypatch.setattr(runtime, "open_source", fake_open)
    source = Source("sim", 1, lambda: int(time.monotonic() * 1000), lambda: 1, 300)
    source.source = "openmv:tcp:127.0.0.1:8081"
    source.live_interval_ms = 40
    worker = threading.Thread(target=source.capture, daemon=True)
    frames = []
    worker.start()
    try:
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and len(frames) < 2:
            item = source.raw.take()
            if item is None:
                time.sleep(0.005)
            else:
                frames.append(item)
    finally:
        source.close()
        release_second.set()
        worker.join(timeout=3)

    assert not worker.is_alive()
    assert calls == [
        (0, ""),
        (1, ""),
        (2, "simulated reconnect failure"),
    ]
    assert [item[1] for item in frames] == [1, 2]
    assert source.error == ""
    assert source.reconnect_attempts == 2
    assert source.reconnects == 1
    assert source.last_reconnect_error == ""
    assert source.reconnecting is False
    assert first.released is True
    # The replacement socket must resume from the last reported servo pose.
    assert second.requested_gimbal == (105, 75)


def _passive_desktop(monkeypatch, tmp_path):
    # Keep Desktop's worker thread from racing the deterministic tick loop.
    monkeypatch.setattr(Desktop, "run", lambda self: None)
    desktop = Desktop(settings(), tmp_path, source="sim")
    desktop.thread.join(1)
    assert not desktop.thread.is_alive()
    # Reuse a passive Source container, but label it as a live Wi-Fi source so
    # tick() has no synthetic sim-frame fallback: every frame is explicit.
    desktop.stream.source = "openmv:tcp:127.0.0.1:8081"
    return desktop


def test_desktop_preview_only_frames_never_authorize_and_fresh_frame_clears_it(
    monkeypatch, tmp_path
):
    desktop = _passive_desktop(monkeypatch, tmp_path)
    pc = desktop.pc
    stream = desktop.stream
    ready_hand = [dict(READY_HAND)]
    try:
        # 1) A fresh accepted frame establishes the last control input.
        fresh_image = image(1)
        first = frame(1000, "NEUTRAL", stream=1) | {"epoch": pc.epoch}
        stream.results.put((fresh_image, first, [], []))
        desktop.now = 1000
        assert desktop.tick() is False
        out = desktop.output
        assert out["state"] == "PREVIEW"
        assert out["pose"] is not None and out["pose"].frame.request_ms == 1000
        assert pc.source == 1000 and pc.seq == first["seq"]
        assert pc.selected is None
        assert out["display"] is first and out["image"] is fresh_image
        assert out["preview_only"] is False
        assert out["preview_reason"] == ""
        assert out["control_age_ms"] == 0 and out["preview_age_ms"] == 0
        assert out["hands"] == []
        assert out["action"] == "STOP"
        assert desktop.last_cmd == "" and desktop.response == ""

        # 2) An OLD raw frame (request older than the last control frame) that
        # only arrives now refreshes the preview but grants no authority, even
        # though it carries a ready pointing hand.
        old_image = image(2)
        old = frame_data(old_image, [], first["seq"] + 1, 900, 1100, stream=1, epoch=pc.epoch)
        stream.preview.put((old_image, old, ready_hand, "link_delayed"))
        desktop.now = 1100
        assert desktop.tick() is False
        out = desktop.output
        assert out["preview_only"] is True
        assert out["preview_reason"] == "link_delayed"
        assert out["preview_state"] == "delayed"
        assert out["display"] is old and out["image"] is old_image
        assert out["preview_age_ms"] == 200 and out["control_age_ms"] == 100
        assert out["hands"] == []
        assert out["stream_notice"] != ""
        # The supervisor never saw the raw frame and nothing was commanded.
        assert pc.state == "PREVIEW"
        assert pc.seq == first["seq"] and pc.source == 1000
        assert pc.last is not None and pc.last.frame.request_ms == 1000
        assert pc.selected is None and pc.neutral is None and pc.candidate is None
        assert desktop.dog.action == "STOP" and not desktop.dog.session
        assert desktop.last_cmd == "" and desktop.response == ""
        assert list(desktop.recent) == [(0, "PREVIEW", "self_check")]

        # 3) A NEW raw frame also stays preview-only: control_age_ms is stale
        # while the visual age is fresh.
        new_image = image(3)
        new = frame_data(new_image, [], first["seq"] + 2, 1400, 1400, stream=1, epoch=pc.epoch)
        stream.preview.put((new_image, new, ready_hand, "inference_delayed"))
        desktop.now = 1400
        assert desktop.tick() is False
        out = desktop.output
        assert out["preview_only"] is True
        assert out["preview_reason"] == "inference_delayed"
        assert out["preview_state"] == "delayed"
        assert out["display"] is new and out["image"] is new_image
        assert out["preview_age_ms"] == 0
        assert out["control_age_ms"] == 400 >= pc.cfg["fresh_ms"]
        assert out["preview_fresh_ms"] == 1500
        assert out["hands"] == []
        assert out["state"] == "PREVIEW"
        assert out["action"] == "STOP"
        assert out["last_cmd"] == "" and out["ack"] == ""
        assert pc.source == 1000 and pc.seq == first["seq"]
        assert pc.last.frame.request_ms == 1000
        assert pc.selected is None and pc.neutral is None and pc.candidate is None
        assert desktop.dog.action == "STOP" and not desktop.dog.session
        assert list(desktop.recent) == [(0, "PREVIEW", "self_check")]

        # 4) Without a new frame the preview-only state persists across ticks.
        desktop.now = 1500
        assert desktop.tick() is False
        out = desktop.output
        assert out["preview_only"] is True
        assert out["display"] is new
        assert out["preview_age_ms"] == 100 and out["control_age_ms"] == 500
        assert out["hands"] == []
        assert pc.source == 1000 and pc.last.frame.request_ms == 1000
        assert desktop.dog.action == "STOP"

        # 5) The next fresh accepted frame clears preview_only and refreshes
        # both the visual and control ages.
        latest_image = image(4)
        latest = frame(1600, "NEUTRAL", stream=1) | {"epoch": pc.epoch}
        stream.results.put((latest_image, latest, [], []))
        desktop.now = 1600
        assert desktop.tick() is False
        out = desktop.output
        assert out["preview_only"] is False
        assert out["preview_reason"] == ""
        assert out["preview_state"] == "ok"
        assert out["display"] is latest and out["image"] is latest_image
        assert out["preview_age_ms"] == 0 and out["control_age_ms"] == 0
        assert out["hands"] == []
        assert out["pose"] is not None and out["pose"].frame.request_ms == 1600
        assert pc.source == 1600 and pc.seq == latest["seq"]
        assert pc.state == "PREVIEW"
        assert desktop.dog.action == "STOP"
        assert list(desktop.recent) == [(0, "PREVIEW", "self_check")]
    finally:
        desktop.close()


@pytest.mark.parametrize("value", [301, 1500, 5000])
def test_settings_accepts_valid_preview_fresh_ms(tmp_path, value):
    text = (ROOT / "config.toml").read_text(encoding="utf-8")
    assert "preview_fresh_ms = 1500" in text
    path = tmp_path / f"preview-{value}.toml"
    path.write_text(
        text.replace("preview_fresh_ms = 1500", f"preview_fresh_ms = {value}"),
        encoding="utf-8",
    )
    config = settings(path)
    assert config["control"]["preview_fresh_ms"] == value
    assert config["control"]["fresh_ms"] == 300


@pytest.mark.parametrize("value", ["299", "300", "5001", '"1500"', "301.0"])
def test_settings_rejects_invalid_preview_fresh_ms(tmp_path, value):
    text = (ROOT / "config.toml").read_text(encoding="utf-8")
    assert "preview_fresh_ms = 1500" in text
    path = tmp_path / "bad-preview.toml"
    path.write_text(
        text.replace("preview_fresh_ms = 1500", f"preview_fresh_ms = {value}"),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="preview_fresh_ms"):
        settings(path)


def test_network_capture_default_timeout_is_1_6():
    parameters = inspect.signature(OpenMVNetworkCapture.__init__).parameters
    assert parameters["timeout"].default == 1.6

    # The default is wired through open_source() as well; FakeTcpCamera,
    # jpeg_frame and reply come from tests/test_openmv_wifi.py.
    jpeg = jpeg_frame()
    camera = FakeTcpCamera(
        lambda request, index: reply(
            MAGIC_JPEG_GIMBAL, index, 48, 32, jpeg, request[4], request[5]
        )
    )
    try:
        capture = open_source(f"openmv:tcp:127.0.0.1:{camera.port}")
        try:
            assert isinstance(capture, OpenMVNetworkCapture)
            assert capture.timeout == 1.6
            ok, picture = capture.read()
            assert ok and picture.shape == (32, 48, 3)
        finally:
            capture.release()
    finally:
        camera.close()
