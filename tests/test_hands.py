import json
import math
import time
from dataclasses import replace

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from motionpaw import hands, media, runtime
from motionpaw.core import Frame, settings
from motionpaw.desktop import Window
from motionpaw.samples import frame


def points(x=120):
    pts = [(x, 100, 0)] * 21
    pts[0] = (x, 155, 0)
    pts[5:9] = [(x, y, 0) for y in [100, 84, 68, 52]]
    pts[17] = (x + 45, 100, 0)
    return pts


def hand(x=120, name="Pointing_Up", score=0.87):
    return hands.observation(points(x), name, score, 320, 240)


def counted_points(count, x=120):
    pts = [(x, 150, 0)] * 21
    pts[0] = (x, 170, 0)
    for offset, (mcp, pip, dip, tip) in enumerate(
        ((5, 6, 7, 8), (9, 10, 11, 12), (13, 14, 15, 16), (17, 18, 19, 20))
    ):
        if offset < count:
            base = x + (offset - 1.5) * 18
            pts[mcp] = (base, 145, 0)
            pts[pip] = (base, 120, 0)
            pts[dip] = (base, 95, 0)
            pts[tip] = (base, 70, 0)
        else:
            base = x + (offset - 1.5) * 18
            pts[mcp] = (base, 145, 0)
            pts[pip] = (base, 150, 0)
            pts[dip] = (base, 155, 0)
            pts[tip] = (base, 160, 0)
    return pts


def bent_index(angle):
    """A one-finger hand whose index finger is bent to ``angle`` at the PIP joint."""
    pts = [(float(x), float(y), float(z)) for x, y, z in counted_points(1)]
    pip = pts[6]
    mcp_x, mcp_y = pts[5][0] - pip[0], pts[5][1] - pip[1]
    theta = math.radians(angle)
    tip_x = mcp_x * math.cos(theta) - mcp_y * math.sin(theta)
    tip_y = mcp_x * math.sin(theta) + mcp_y * math.cos(theta)
    pts[8] = (pip[0] + tip_x * 2.4, pip[1] + tip_y * 2.4, 0.0)
    return pts


def sample(t):
    return Frame(**frame(t), epoch=0)


def test_offline_hand_model(monkeypatch, tmp_path):
    monkeypatch.setattr("socket.socket.connect", lambda *args: pytest.fail("network"))
    with hands.HandModel() as model:
        assert not model.infer(np.zeros((240, 320, 3), np.uint8), 1)
    path = tmp_path / "broken.task"
    path.write_bytes(b"bad")
    with pytest.raises(ValueError):
        media.model_bytes(path, hands.SHA256)


@pytest.mark.parametrize("name", list(hands.NAMES))
def test_supported_labels_and_threshold(name):
    assert hand(name=name)["gesture"] == name
    assert hand(name=name, score=0.64)["gesture"] == "UNKNOWN"


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_finger_count_ignores_classifier_label(count):
    result = hands.observation(counted_points(count), "Unknown", 0.2, 320, 240)
    assert result["finger_count"] == count
    assert result["finger_ready"]


def test_finger_extension_hysteresis_enters_easier_and_retracts_harder():
    def flags(points, previous=None):
        scale = max(
            math.dist(points[0][:2], points[9][:2]),
            math.dist(points[5][:2], points[17][:2]),
        )
        return hands.finger_flags(points, scale, previous)

    # Old enter threshold was 135 degrees; a hand at 134 degrees is now accepted.
    assert flags(bent_index(134))[0]
    # In the 120..132 degree band the previous state decides. A finger that
    # was already extended stays extended, while a fresh extension does not.
    marginal = bent_index(125)
    assert not flags(marginal)[0]
    assert flags(marginal, (True, False, False, False))[0]
    scale = max(
        math.dist(marginal[0][:2], marginal[9][:2]),
        math.dist(marginal[5][:2], marginal[17][:2]),
    )
    assert hands.finger_count(marginal, scale, (True, False, False, False)) == 1
    # Folding below the hold threshold retracts even with the prior extension.
    assert not flags(bent_index(119), (True, False, False, False))[0]


def test_one_euro_suppresses_rest_jitter_without_delaying_real_motion():
    base = [(100.0, 100.0, 0.0)] * 21
    resting = hands.LandmarkSmoother()
    xs = []
    for i in range(30):
        offset = 1.0 if i % 2 else -1.0
        jitter = [(p[0] + offset, p[1] + offset * 0.5, p[2]) for p in base]
        out = resting.update(jitter, i * 50)
        xs.append(out[0][0])
    assert max(xs[10:]) - min(xs[10:]) < 0.5  # raw peak-to-peak here is 2 px

    moving = hands.LandmarkSmoother()
    for i in range(10):
        moving.update(base, i * 50)
    shifted = [(p[0] + 60.0, p[1], p[2]) for p in base]
    first = moving.update(shifted, 500)[0][0]
    assert 140.0 <= first < 160.0  # most of a real 60 px move is visible immediately
    for i in range(1, 4):
        out = moving.update(shifted, 500 + i * 50)
    assert out[0][0] > 158.5  # and the small residual lag clears within a few frames


def test_hand_preview_debounces_switches_but_first_command_is_immediate(monkeypatch):
    class RawLandmarks:
        def update(self, points, timestamp):
            return points

    monkeypatch.setattr(hands, "LandmarkSmoother", RawLandmarks)
    tracker = hands.HandPreview(settings()["control"])

    def feed(t, count):
        raw = hands.observation(counted_points(count), "Unknown", 0.2, 320, 240)
        return tracker.update([raw], sample(t))[0]

    first = feed(0, 1)
    assert first["finger_count"] == first["finger_command"] == 1
    assert feed(80, 2)["finger_command"] is None  # one flicker frame is not a switch
    assert feed(160, 1)["finger_command"] == 1
    # Two 2-finger frames among the last three (2, 1, 2) confirm the change.
    switched = feed(240, 2)
    assert switched["finger_count"] == switched["finger_command"] == 2

    other = hands.HandPreview(settings()["control"])

    def feed_other(t, count):
        raw = hands.observation(counted_points(count), "Unknown", 0.2, 320, 240)
        return other.update([raw], sample(t))[0]

    assert feed_other(0, 1)["finger_command"] == 1
    assert feed_other(80, 2)["finger_command"] is None
    assert feed_other(160, 2)["finger_command"] == 2  # two consecutive 2s win the vote
    # An invalid frame never emits the previous command as if it were fresh.
    assert feed_other(240, 0)["finger_command"] is None
    assert feed_other(320, 2)["finger_command"] == 2


def test_reject_invalid_and_uncertain_projections():
    assert hand()["direction"] == "上"
    pts = points()
    pts[5:9] = [(x, 100, 0) for x in range(120, 184, 16)]
    assert hands.direction(pts, 55) == "右"
    pts[6] = (120, 50, 0)
    assert not hands.direction(pts, 55)
    pts[5:9] = [(120, 100, z) for z in range(0, 80, 20)]
    assert hands.observation(pts, "Pointing_Up", 0.9, 320, 240)["issue"] == "方向不确定"
    assert hand(-1)["issue"] == "手未完整入镜"
    assert hands.observation(pts[:20], "Open_Palm", 0.9, 320, 240) is None
    assert hands.observation([(0, 0, 0)] * 21, "Open_Palm", 0.99, 320, 240)["issue"] == "请靠近镜头"
    assert hand(score=float("nan"))["score"] == 0


def test_false_pose_in_closeup_is_not_selectable():
    person = sample(0).people[0]
    assert not hands.closeup_conflict([person], [hand()])
    person[0], person[3] = [121, 130, 0.9], [163, 130, 0.9]
    assert hands.closeup_conflict([person], [hand()])
    assert not hands.closeup_conflict([person, person], [hand()])


def test_hand_tracking_resets_and_matches_by_wrist():
    tracker = hands.HandPreview(settings()["control"])
    for t in (0, 200, 400):
        result = tracker.update([hand(10), hand(170)], sample(t))
        assert all(h["stable"] == (t == 400) for h in result)
    assert tracker.update([hand(170)], sample(500))[0]["stable"]
    assert not tracker.update([hand(170, name="Open_Palm")], sample(600))[0]["stable"]
    tracker.update([], sample(700))
    assert tracker.update([hand(170)], sample(800))[0]["samples"] == 1
    assert tracker.update([hand(170)], sample(1100))[0]["samples"] == 1
    assert tracker.update([hand(170)], sample(1100))[0]["samples"] == 1
    assert tracker.update([hand(170)], replace(sample(1200), stream_id=2))[0]["samples"] == 1
    assert (
        tracker.update([hand(170)], replace(sample(1300), stream_id=2, epoch=1))[0]["samples"] == 1
    )
    assert (
        tracker.update([hand(10)], replace(sample(1400), stream_id=2, epoch=1))[0]["samples"] == 1
    )


def test_hand_only_preview_journal_and_switch(monkeypatch, tmp_path):
    class FakeHands:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def infer(self, *args):
            return [hand(), hand(210, "Closed_Fist")]

    def forbidden_pose(*args, **kwargs):
        pytest.fail("hand-only live preview must never open the upper-body model")

    cfg = settings()
    cfg["control"]["hand_only"] = True  # Pure-hand mode remains available as an option.
    cfg["control"]["hand_auto"] = False  # Keep this switch/journal test in preview.
    monkeypatch.setattr(runtime, "Landmarker", forbidden_pose)
    monkeypatch.setattr(runtime, "HandModel", FakeHands)
    app = QApplication.instance() or QApplication([])
    window = Window(cfg, tmp_path, media.STUDIO)
    assert not window.enable.isEnabled() and not window.select.isEnabled()
    window.setAttribute(Qt.WA_DontShowOnScreen)
    window.show()

    def wait(predicate):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        pytest.fail(str(window.engine.error))

    try:
        wait(lambda: "已识别" in window.hand_rows[0][1].text())
        assert "立即执行" in window.hand_rows[0][1].text()
        assert "握拳" in window.hand_rows[1][0].text()
        wait(
            lambda: len(window.engine.output["hands"]) == 2
            and all(h.get("finger_stable") for h in window.engine.output["hands"])
        )
        assert window.hand_panel.isVisible() and not window.select.isEnabled()
        assert not window.select.isVisible() and not window.enable.isVisible()
        assert window.follow_button.isVisible()
        assert window.follow_button.isEnabled()
        assert "追手" in window.follow_button.text()
        window.follow_button.click()
        wait(lambda: window.engine.output["track_enabled"])
        wait(lambda: window.engine.output["track_target"] is not None)
        tracked = window.engine.output
        assert tracked["track_target"].source == "双手"
        assert tracked["track_target"].hands == 2
        assert tracked["track_candidates"] and all(
            candidate.source in ("手部", "双手") for candidate in tracked["track_candidates"]
        )
        assert "只跟随平滑后的手部关键点" in window.hint.text()
        assert not window.select.isVisible() and not window.enable.isVisible()
        window.follow_button.click()
        wait(lambda: not window.engine.output["track_enabled"])
        assert window.engine.output["action"] == "STOP"
        assert not window.viewer.grab().isNull()
        assert not window.sources_dialog.isVisible()
        window.sources_button.click()
        wait(lambda: window.sources_dialog.isVisible())
        assert not window.sources_dialog.isModal()
        window.change("sim")
        wait(lambda: window.sim_panel.isVisible())
        assert not window.viewer.info["hands"] and not window.hand_panel.isVisible()
        window.sources_dialog.close()
        assert window.follow_button.isVisible()
        assert window.latency_value.isVisible()
        assert window.robot_preview.isVisible()
    finally:
        window.close()
    log = (window.engine.journal.folder / "events.jsonl").read_text(encoding="utf-8")
    events = [json.loads(line) for line in log.splitlines()]
    assert any(e.get("hand_stable") == "1|1" for e in events)
    assert all(e["event"] != "device_start" for e in events)


def test_hand_only_follow_starts_on_one_hand_without_pose_model(monkeypatch, tmp_path):
    class FakeHands:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def infer(self, *args):
            return [hand(60)]

    def forbidden_pose(*args, **kwargs):
        pytest.fail("hand-only follow must not open the upper-body model")

    cfg = settings()
    cfg["control"]["hand_only"] = True
    cfg["control"]["hand_auto"] = False
    monkeypatch.setattr(runtime, "Landmarker", forbidden_pose)
    monkeypatch.setattr(runtime, "HandModel", FakeHands)
    app = QApplication.instance() or QApplication([])
    window = Window(cfg, tmp_path, media.STUDIO)
    window.setAttribute(Qt.WA_DontShowOnScreen)
    window.show()

    def wait(predicate):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            app.processEvents()
            if predicate():
                return
            time.sleep(0.01)
        pytest.fail(str(window.engine.error or window.engine.output))

    try:
        wait(lambda: bool(window.engine.output and window.engine.output["hands"]))
        assert window.follow_button.isVisible() and window.follow_button.isEnabled()
        assert not window.engine.output["track_enabled"]
        window.follow_button.click()
        wait(lambda: window.engine.output["track_enabled"])
        wait(
            lambda: window.engine.output["track_target"] is not None
            and abs(window.engine.output["track_angles"][0]) > 0.2
        )
        out = window.engine.output
        assert out["track_status"] == "手部跟随中"
        assert len(out["track_candidates"]) == 1
        assert out["track_candidates"][0].source == "手部"
        assert out["track_candidates"][0].hands == 1
        # The lone hand is well left of centre: the simulated gimbal must pan
        # toward it using hand geometry only. No pose object was ever opened.
        assert out["track_angles"][0] < -0.2
        assert out["pose"].frame.people == []
        assert out["hands"][0]["finger_count"] == 1
        assert "追手：手部跟随中" in window.hint.text()
        assert window.viewer.track_boxes
        window.follow_button.click()
        wait(lambda: not window.engine.output["track_enabled"])
        assert window.engine.output["track_status"] == "手部跟随关闭"
        assert window.follow_button.isEnabled()
    finally:
        window.close()
