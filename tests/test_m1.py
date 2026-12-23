import csv
import json
import time

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from motionpaw import media
from motionpaw.core import ROOT, Frame, settings
from motionpaw.desktop import Window
from motionpaw.gimbal import Gimbal
from motionpaw.runtime import Desktop, Journal, Slot
from motionpaw.samples import frame
from motionpaw.simulation import Simulation, read_rows
from motionpaw.vision import Keypoints


def test_corrupt_model(tmp_path):
    path = tmp_path / "model.task"
    path.write_bytes(b"truncated")
    with pytest.raises(ValueError):
        media.model_bytes(path)


def test_ten_offline_frames(monkeypatch):
    def deny(*a, **kw):
        pytest.fail("socket connection")

    monkeypatch.setattr("socket.socket.connect", deny)
    cap = media.open_source(media.STUDIO)
    try:
        with media.Landmarker() as model:
            for i in range(10):
                ok, img = cap.read()
                assert ok
                people = model.infer(img, round(1000 * i / 12))
                assert len(people) == 1 and len(people[0]) == 6
    finally:
        cap.release()


def test_camera_backend_substitute(monkeypatch):
    calls = []

    class Fake:
        def __init__(self, index):
            calls.append(index)

        def set(self, *args):
            calls.append(args)

        def isOpened(self):
            return True

    monkeypatch.setattr(media.cv2, "VideoCapture", Fake)
    assert isinstance(media.open_source(2), Fake)
    assert calls[0] == 2
    with pytest.raises(ValueError):
        media.open_source("http://localhost/a.mp4")
    assert len(calls) == 2


def test_multiple_and_direction_preview():
    key = Keypoints(settings()["vision"])
    f = frame(100, "LEFT")
    p = key.infer(Frame(**f, epoch=0), 100)
    assert len(media.directions(p)) == 1
    f["people"] *= 2
    p = key.infer(Frame(**f, epoch=0), 100)
    assert p.error == "multiple_people" and not media.directions(p)


def test_projected_axes_converge():
    cfg = settings()
    key = Keypoints(cfg["vision"])
    g = Gimbal(cfg["gimbal"])
    g.fixed_view = True
    for t in range(0, 15000, 100):
        p = key.infer(Frame(**frame(t, dx=40, dy=60), epoch=0), t)
        assert not g.update(p)
    assert 0 < g.angles[0] < 15 and 0 < g.angles[1] < 15
    assert not any(g.active)


def test_mismatch_does_not_drive():
    with (ROOT / "reports/M1/predictions.csv").open(encoding="utf-8-sig") as f:
        data = list(csv.DictReader(f))
    assert len(data) == 239
    assert data[203]["predicted"] == "FORWARD" and data[203]["expected"] == "UNKNOWN"
    rows = []
    # Use the real model's neutral interval and STOP transition as input.
    for i, pred in enumerate(data[177:219]):
        t = round(i * 1000 / 12 / 20) * 20
        f = frame(t) | {"people": json.loads(pred["points"]), "width": 640, "height": 480}
        rows.append({"ms": t, "frame": f, "events": {0: ["select"], 21: ["enable"]}.get(i, [])})
    log = Simulation().run(rows)
    assert any(e.get("reason") == "enabled" for e in log)
    assert any(e.get("reason") == "gesture_stop" for e in log)
    assert not any(e["event"] == "device_start" for e in log)


def test_recorded_desktop_replay():
    path = ROOT / "reports/M1/session.jsonl"
    observed = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    replay = Simulation().run(read_rows(path))

    def motion(log):
        return [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"]

    # The recording was made with the old stable-finger gate.  Replay now follows
    # the deliberate immediate-hand policy (first two starts move one refresh
    # earlier); directions and release/stop timing remain unchanged.
    assert motion(replay) == [(8586, "FORWARD"), (12766, "LEFT"), (16929, "RIGHT")]
    assert [a for _, a in motion(replay)] == [a for _, a in motion(observed)]
    assert [a for _, a in motion(observed)] == ["FORWARD", "LEFT", "RIGHT"]
    assert replay[-1]["output"] == "STOP"


def test_nonblocking_journal_error(tmp_path):
    block = tmp_path / "file"
    block.write_text("existing")
    writer = Journal(block, settings())
    writer.thread.join(2)
    assert writer.error
    writer.add({"event": "input"})
    writer.close()
    assert block.read_text() == "existing"


def test_worker_slot():
    slot = Slot()
    slot.put("old")
    slot.put("new")
    assert slot.take() == "new" and slot.take() is None and slot.drops == 1


def wait_for(predicate, app=None, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if app:
            app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("condition did not occur in time")


def test_ui_space_focus_reconnect(tmp_path):
    app = QApplication.instance() or QApplication([])
    cfg = settings()
    cfg["control"]["arm_gestures"] = True  # Exercise the explicit legacy arm-button workflow.
    w = Window(cfg, tmp_path)
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    try:
        wait_for(lambda: w.engine.output and w.engine.output["pose"] and w.select.isEnabled(), app)
        w.select.click()
        wait_for(w.enable.isEnabled, app)
        w.enable.click()
        wait_for(lambda: w.engine.output["state"] == "READY", app)
        w.buttons["FORWARD"].click()
        wait_for(lambda: w.engine.output["action"] == "FORWARD", app)
        QTest.keyClick(w, Qt.Key_Space)
        wait_for(lambda: w.engine.output["state"] == "STOPPED", app)
        assert w.engine.output["action"] == "STOP"
        w.buttons["NEUTRAL"].click()
        wait_for(w.reset.isEnabled, app)
        w.reset.click()
        wait_for(lambda: w.engine.output["state"] == "PREVIEW", app)
        app.sendEvent(w, QEvent(QEvent.WindowDeactivate))
        # No operator/control has been authorized in PREVIEW, so losing focus
        # must not latch STOP and force a manual reset.  It only suspends
        # automatic hand authorization until the window is focused again.
        wait_for(lambda: not w.engine.output["focused"], app)
        assert w.engine.output["state"] == "PREVIEW"
        assert not w.engine.output["can_reset"]
        # Activation reporting belongs in eventFilter.  Do not reintroduce a
        # Python QMainWindow.event() override: super().event() crashes in
        # shiboken6 6.12 on real Windows activation events.
        assert "event" not in Window.__dict__
        app.sendEvent(w, QEvent(QEvent.WindowActivate))
        wait_for(lambda: w.engine.output["can_reset"], app)
        w.change("sim")
        wait_for(lambda: w.engine.output["stream"] == 2, app)
        assert w.engine.output["state"] == "STOPPED"
    finally:
        w.close()
    assert not w.engine.thread.is_alive()
    assert (w.engine.journal.folder / "events.csv").is_file()


def test_ui_watchdog(tmp_path):
    engine = Desktop(settings(), tmp_path)
    try:
        engine.heartbeat = engine.clock()
        wait_for(lambda: engine.output and engine.output["reason"] == "ui_timeout")
        assert engine.output["state"] == "STOPPED"
    finally:
        engine.close()


def test_video_seek_new_stream(tmp_path, monkeypatch):
    class Substitute:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def infer(self, *a):
            return []

    monkeypatch.setattr("motionpaw.runtime.Landmarker", Substitute)
    engine = Desktop(settings(), tmp_path, media.STUDIO)
    try:
        wait_for(lambda: engine.output and engine.output["position"] > 0)
        engine.send("seek", 110)
        wait_for(lambda: engine.output["stream"] == 2 and engine.output["position"] >= 111)
        assert engine.output["state"] == "STOPPED"
        assert engine.output["pose"].frame.seq >= 111
        assert engine.output["action"] == "STOP"
    finally:
        engine.close()
