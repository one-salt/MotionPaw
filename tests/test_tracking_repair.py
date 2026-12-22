"""Regression tests. These use synthetic data and do not validate hardware."""

from types import SimpleNamespace

import cv2
import numpy as np
from test_tracking import hand_at, pose

from motionpaw import runtime
from motionpaw.runtime import Desktop, Source
from motionpaw.temporal import DetectionBridge
from motionpaw.tracking import candidates


def test_unmatched_face_remains_visible_beside_another_body():
    targets = candidates([pose(70, span=35)], [], [((270, 45), (22, 28))], 320, 240)
    assert len(targets) == 2
    assert any(t.source == "头脸" for t in targets)


def test_cropped_body_does_not_override_head_target():
    person = pose(160, cy=190, span=90)
    person[2][1] = person[5][1] = 275
    target = candidates([person], [], [((160, 85), (35, 42))], 320, 240)[0]
    assert target.source.startswith("头脸")
    assert target.center[1] < 110


def test_flow_bridge_expires_from_last_detection():
    image = np.random.default_rng(5).integers(0, 255, (240, 320, 3), dtype=np.uint8)
    bridge = DetectionBridge(hold_ms=240)
    hands, _ = bridge.update(image, [hand_at(120)], [], 0)
    assert len(hands) == 1
    hands, _ = bridge.update(image.copy(), [], [], 100)
    assert hands and hands[0]["tracked"] and hands[0]["gesture"] == "UNKNOWN"
    hands, _ = bridge.update(image.copy(), [], [], 241)
    assert hands == []


def test_flow_rejects_missing_image_features():
    bridge = DetectionBridge()
    image = np.zeros((240, 320, 3), np.uint8)
    bridge.update(image, [hand_at(120)], [], 0)
    assert bridge.update(image, [], [], 100)[0] == []


def test_flow_follows_real_image_translation():
    image = np.random.default_rng(9).integers(0, 255, (240, 320, 3), dtype=np.uint8)
    shifted = cv2.warpAffine(image, np.float32([[1, 0, 4], [0, 1, 2]]), (320, 240))
    bridge = DetectionBridge()
    bridge.update(image, [], [((120, 100), (40, 40))], 0)
    _, faces = bridge.update(shifted, [], [], 50)
    assert len(faces) == 1
    assert np.linalg.norm(np.array(faces[0][0]) - (124, 102)) < 1


def test_gimbal_stale_command_and_stop_hold_last_ack():
    source = Source("sim", 1, lambda: 1000, lambda: 1, 200)
    calls = []
    cap = SimpleNamespace(gimbal_angles=(104, 82), set_gimbal=lambda *a: calls.append(a))
    source.set_gimbal(40, -30)
    source.apply_gimbal(cap)
    assert calls[-1] == (130, 60)
    source.gimbal_updated = 0
    source.apply_gimbal(cap)
    assert calls[-1] == (104, 82)
    source.set_gimbal(60, -60)
    source.hold_gimbal()
    source.apply_gimbal(cap)
    assert calls[-1] == (104, 82)
    assert source.gimbal_target is None


def test_single_slow_inference_is_dropped_and_next_frame_recovers(monkeypatch):
    now = [0]
    source = Source("sim", 1, lambda: now[0], lambda: 1, 200)
    image = np.zeros((240, 320, 3), np.uint8)
    tasks = iter([(image, 1, 100, 100, 1), (image, 2, 400, 400, 1)])

    def take():
        task = next(tasks)
        now[0] = task[2]
        return task

    class Model:
        def __enter__(self):
            self.calls = 0
            return self

        def __exit__(self, *args):
            pass

        def infer(self, image, timestamp):
            self.calls += 1
            if self.calls == 2:
                now[0] += 250
            return []

    class NoCaptureThread:
        def __init__(self, **kwargs):
            pass

        def start(self):
            pass

    outputs = []

    def put(value):
        outputs.append(value)
        source.closed.set()

    source.raw.take = take
    source.results.put = put
    monkeypatch.setattr(runtime, "Thread", NoCaptureThread)
    monkeypatch.setattr(runtime, "Landmarker", Model)
    monkeypatch.setattr(runtime, "HandModel", Model)
    source.process()
    assert source.error == ""
    assert len(outputs) == 1 and outputs[0][1]["seq"] == 2
    assert source.gimbal_hold


def recovery_desktop():
    desktop = Desktop.__new__(Desktop)
    desktop.now = 100
    desktop.track_enabled = True
    desktop.track_gimbal = SimpleNamespace(hold=lambda: None)
    desktop.target_tracker = SimpleNamespace(reset=lambda: None)
    desktop.stream = Source("sim", 1, lambda: desktop.now, lambda: 1, 300)
    desktop.stream.gimbal_supported = True
    desktop.stream.gimbal_angles = (47, 117)
    desktop.emit = lambda *args, **kwargs: None
    return desktop


def test_manual_center_refreshes_until_ack_and_disables_follow():
    desktop = recovery_desktop()
    desktop.move_gimbal()
    assert not desktop.track_enabled
    for now in (100, 500, 1000, 2500):
        desktop.now = now
        desktop.update_manual_gimbal()
        assert desktop.stream.gimbal_target == (0, 0)
        assert desktop.stream.gimbal_updated == now
    desktop.stream.gimbal_angles = (89, 90)
    desktop.update_manual_gimbal()
    assert desktop.manual_gimbal is not None
    desktop.stream.gimbal_angles = (90, 90)
    desktop.update_manual_gimbal()
    assert desktop.manual_gimbal is None
    assert desktop.stream.gimbal_hold
    assert desktop.stream.gimbal_target is None


def test_manual_step_uses_board_ack_and_clamps_to_board_range():
    desktop = recovery_desktop()
    desktop.move_gimbal((0, -10))
    assert desktop.manual_gimbal[0] == (-43, 17)
    desktop.stream.gimbal_angles = (150, 30)
    desktop.move_gimbal((10, -10))
    assert desktop.manual_gimbal[0] == (60, -60)


def test_manual_move_times_out_and_holds():
    desktop = recovery_desktop()
    desktop.move_gimbal()
    desktop.now += 8000
    desktop.update_manual_gimbal()
    assert desktop.manual_gimbal is None
    assert desktop.stream.gimbal_hold


def test_manual_move_rejects_unknown_board_angles():
    desktop = recovery_desktop()
    desktop.stream.gimbal_angles = None
    desktop.move_gimbal()
    assert desktop.manual_gimbal is None
    assert desktop.stream.gimbal_target is None
