import json
import time
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from motionpaw import media, runtime
from motionpaw.core import settings
from motionpaw.desktop import STYLE, Window
from motionpaw.hands import observation
from motionpaw.tracking import HandTracker, Target, TargetTracker, candidates


def pose(cx, cy=100, span=60):
    return [
        [cx - span / 2, cy, 0.95],
        [cx - span / 2, cy + 12, 0.95],
        [cx - span / 2, cy + 24, 0.95],
        [cx + span / 2, cy, 0.95],
        [cx + span / 2, cy + 12, 0.95],
        [cx + span / 2, cy + 24, 0.95],
    ]


def hand_at(x, y=120):
    pts = [(x, y, 0.0)] * 21
    pts[0] = (x, y, 0.0)
    for i in range(5):
        pts[5 + i] = (x - 8, y - 20 + i * 4, 0.0)
    for i in range(4):
        pts[17 + i] = (x + 8, y - 12 + i * 4, 0.0)
    h = observation(pts, "Open_Palm", 0.9, 320, 240)
    assert h
    return h


def test_person_target_uses_head_shoulders_and_both_hands():
    p = pose(160)
    a, b = hand_at(120), hand_at(200)
    tracks = candidates([p], [a, b], [((158, 54), (18, 22))], 320, 240)
    assert len(tracks) == 1
    t = tracks[0]
    assert t.source == "头脸+手部+上半身" and t.hands == 2
    assert t.box[0] < 120 and t.box[2] > 200 and t.box[1] < 45
    assert 140 < t.center[0] < 180 and t.center[1] < 110


def test_fallback_heads_or_hands_and_ambiguity():
    faces = [((65, 60), (20, 24)), ((250, 58), (18, 22))]
    assert len(candidates([], [], faces, 320, 240)) == 2
    one = candidates([], [hand_at(100)], [], 320, 240)
    assert len(one) == 1 and one[0].source == "手部"
    pair = candidates([], [hand_at(125), hand_at(165)], [], 320, 240)
    assert len(pair) == 1 and pair[0].source == "双手"
    apart = candidates([], [hand_at(45), hand_at(270)], [], 320, 240)
    assert len(apart) == 2


def test_track_selection_latches_identity_and_does_not_switch_after_loss():
    a = Target((80.0, 100.0), (80.0, 100.0), 40, (50, 50, 110, 150), "上半身")
    b = Target((245.0, 100.0), (245.0, 100.0), 45, (210, 50, 280, 150), "上半身")
    tracker = TargetTracker()
    assert tracker.update([a, b], 0) == (None, "多人，请点选")
    assert tracker.select([a, b], (245, 100)) == b
    moved = replace(b, anchor=(260.0, 105.0), center=(263.0, 110.0))
    assert tracker.update([a, moved], 100) == (moved, "已锁定")
    assert tracker.update([a], 200) == (None, "目标歧义，保持云台")
    assert tracker.lost
    assert tracker.update([a], 300) == (None, "目标歧义，保持云台")
    tracker.reset()
    assert tracker.update([a], 0) == (a, "正在确认单人")
    assert tracker.update([a], 499) == (a, "正在确认单人")
    assert tracker.update([a], 500) == (a, "单人目标已锁定")
    assert tracker.update([a, b], 600) == (a, "已锁定")


def test_ambiguous_auto_selection_resets_single_timer():
    tracker = TargetTracker()
    a = Target((90, 90), (90, 90), 40, (1, 1, 2, 2), "头脸")
    b = replace(a, anchor=(220, 90))
    assert tracker.update([a], 0)[0] == a
    assert tracker.update([a, b], 300) == (None, "多人，请点选")
    assert tracker.update([a], 400) == (a, "正在确认单人")


def test_hand_tracker_acquires_immediately_and_follows_the_same_visible_hand():
    hand = Target((70.0, 120.0), (70.0, 110.0), 38, (45, 70, 95, 150), "手部", 1)
    tracker = HandTracker()
    assert tracker.update([], 0) == (None, "等待手部入镜")
    assert not tracker.locked

    # A lone hand needs no body-style identity confirmation before panning.
    assert tracker.update([hand], 0) == (hand, "手部跟随中")
    assert tracker.locked and not tracker.lost

    # Follow real translation beyond the old body-identity association radius.
    moved = replace(hand, anchor=(150.0, 122.0), center=(150.0, 112.0))
    assert tracker.update([moved], 100) == (moved, "手部跟随中")
    other = replace(hand, anchor=(280.0, 120.0), center=(280.0, 110.0))
    near = replace(moved, anchor=(158.0, 124.0), center=(158.0, 114.0))
    assert tracker.update([other, near], 200) == (near, "手部跟随中")

    # Loss freezes the gimbal; reappearance resumes the nearest visible hand.
    assert tracker.update([], 300) == (None, "手部暂时丢失，保持云台")
    assert tracker.locked and tracker.lost
    assert tracker.update([other], 400) == (other, "手部跟随中")
    assert not tracker.lost

    # Two separated hands stay ambiguous until one is explicitly clicked.
    tracker.reset()
    assert tracker.update([hand, other], 0) == (None, "多只手，请点选要跟随的手部")
    assert tracker.select([hand, other], other.anchor) is other
    assert tracker.update([hand, other], 100)[0] is other


def test_live_preview_tracks_sticky_target_using_simulated_gimbal(monkeypatch, tmp_path):
    class FakePose:
        heads = [((160.0, 55.0), (18.0, 22.0))]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def infer(self, image, timestamp):
            return [pose(174, 105, 70)]

    class FakeHands:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def infer(self, image, timestamp):
            return []

    monkeypatch.setattr(runtime, "Landmarker", FakePose)
    monkeypatch.setattr(runtime, "HandModel", FakeHands)
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    cfg = settings()
    cfg["control"]["hand_only"] = False  # The optional upper-body tracking mode still exists.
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
        raise AssertionError(window.engine.error or window.engine.output)

    try:
        wait(lambda: window.follow_button.isEnabled())
        window.follow_button.click()
        wait(lambda: window.engine.output["track_status"] == "单人目标已锁定")
        snapshot = window.engine.output
        assert snapshot["track_enabled"]
        assert snapshot["track_target"].source == "头脸+上半身"
        assert any(abs(a) > 0 for a in snapshot["track_angles"])
        assert snapshot["track_axis_target"] != (0.5, 0.48)
        assert snapshot["action"] == "STOP"
        assert not any(
            e["event"] == "device_start"
            for e in list(
                map(
                    json.loads,
                    (window.engine.journal.folder / "events.jsonl")
                    .read_text(encoding="utf-8")
                    .splitlines(),
                )
            )
        )
        assert window.viewer.track_boxes
        window.follow_button.click()
        wait(lambda: not window.engine.output["track_enabled"])
    finally:
        window.close()
    rows = list(
        map(
            json.loads,
            (window.engine.journal.folder / "events.jsonl")
            .read_text(encoding="utf-8")
            .splitlines(),
        )
    )
    assert any(
        row["event"] == "tracking" and row.get("follow_state") == "单人目标已锁定" for row in rows
    )


def test_shoulder_candidate_survives_low_confidence_wrists():
    person = pose(160)
    person[2][2] = 0.1
    person[5][2] = 0.1
    tracks = candidates([person], [], [], 320, 240)
    assert len(tracks) == 1 and tracks[0].source == "上半身"
    assert tracks[0].box[1] < 100 and tracks[0].box[3] < 160


def test_partial_body_pose_uses_reliable_shoulders_and_nearby_offscreen_wrists():
    person = pose(160)
    person[2][1] = 264
    person[5][1] = 268
    tracks = candidates([person], [], [], 320, 240)
    assert len(tracks) == 1
    assert tracks[0].source == "上半身"
    assert tracks[0].box[3] == 240
    assert tracks[0].center[1] > 150

    person = pose(160)
    person[2][0] = 500
    person[5][0] = -200
    tracks = candidates([person], [], [], 320, 240)
    assert len(tracks) == 1
    assert tracks[0].box[0] > 100 and tracks[0].box[2] < 220


def test_partially_cropped_shoulder_can_anchor_visible_wrist():
    person = pose(40, cy=100, span=160)
    tracks = candidates([person], [], [], 320, 240)
    assert len(tracks) == 1
    assert tracks[0].source == "上半身"
    assert tracks[0].box[0] == 0

    person = pose(-100, cy=100, span=120)
    assert candidates([person], [], [], 320, 240) == []
