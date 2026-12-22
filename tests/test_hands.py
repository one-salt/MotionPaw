import json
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
    class FakePose:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def infer(self, *args):
            return []

    class FakeHands(FakePose):
        def infer(self, *args):
            return [hand(), hand(210, "Closed_Fist")]

    monkeypatch.setattr(runtime, "Landmarker", FakePose)
    monkeypatch.setattr(runtime, "HandModel", FakeHands)
    app = QApplication.instance() or QApplication([])
    window = Window(settings(), tmp_path, media.STUDIO)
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
        wait(lambda: "已稳定" in window.hand_rows[0][1].text())
        assert "握拳" in window.hand_rows[1][0].text()
        assert window.hand_panel.isVisible() and not window.select.isEnabled()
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
