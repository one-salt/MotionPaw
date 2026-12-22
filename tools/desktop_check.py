"""Drive a hidden native Qt window through a real, local video cycle."""

import json
import time
from shutil import copyfile

from PySide6.QtCore import Qt

from motionpaw.core import ROOT, settings
from motionpaw.desktop import STUDIO, STYLE, QApplication, Window
from motionpaw.simulation import Simulation, read_rows


def main():
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    w = Window(settings(), ROOT / "runs", STUDIO)
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    grab = None
    start = time.monotonic()
    selected = False
    folder = ROOT / "reports" / "M1"
    try:
        while time.monotonic() - start < 60:
            app.processEvents()
            time.sleep(0.007)
            s = w.engine.output
            if not s:
                continue
            if s["error"]:
                break
            if w.select.isEnabled() and not selected and s["pose"]:
                w.select.click()
                selected = True
            if w.enable.isEnabled():
                w.enable.click()
            if grab is None and s["action"] == "FORWARD" and w.fields["out"].text() == "前进":
                grab = w.grab()
    finally:
        w.close()
    path = w.engine.journal.folder / "events.jsonl"
    print(path)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def starts(log):
        return [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"]

    print(starts(rows))
    assert [a for t, a in starts(rows)] == ["FORWARD", "LEFT", "RIGHT"]
    assert any(r.get("reason") == "gesture_stop" for r in rows)
    assert rows[-1]["output"] == "STOP"
    assert grab and grab.save(str(folder / "video.png"))
    replay = Simulation().run(read_rows(path))
    assert starts(replay) == starts(rows)
    copyfile(path, folder / "session.jsonl")
    copyfile(path.with_suffix(".csv"), folder / "session.csv")
    copyfile(path.parent / "config.json", folder / "config.json")
    print("PASS")


if __name__ == "__main__":
    main()
