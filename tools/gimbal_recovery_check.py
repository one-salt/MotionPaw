"""Explicit real-device recovery check. Moves both axes and leaves follow off."""

import json
import time

import cv2
from PySide6.QtCore import QTimer

from motionpaw.core import ROOT, settings
from motionpaw.desktop import STYLE, QApplication, Window


def main():
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = Window(settings(), ROOT / "runs", "openmv:COM7")
    window.show()
    folder = ROOT / "reports" / "gimbal" / "tilt_recovery"
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    next_step = started
    step = 0
    rows = []

    def sample():
        nonlocal next_step, step
        snapshot = window.engine.output
        if not snapshot or snapshot.get("image") is None:
            return
        now = time.monotonic()
        if now < next_step:
            return
        if snapshot.get("error"):
            timer.stop()
            print(snapshot["error"], flush=True)
            return
        rows.append({
            "elapsed_s": round(now - started, 2),
            "board_setpoint": snapshot["hardware_gimbal_angles"],
            "follow_enabled": snapshot["track_enabled"],
            "status": snapshot["track_status"],
        })
        cv2.imwrite(str(folder / f"ui_step_{step}.jpg"), snapshot["image"])
        if step == 0:
            window.gimbal_buttons[2].click()
        elif step == 1:
            window.gimbal_buttons[1].click()
        elif step == 2:
            window.gimbal_buttons[0].click()
        else:
            timer.stop()
            window.grab().save(str(folder / "desktop_recovered.png"))
            result = {
                "source": "real OpenMV COM7",
                "run_id": window.engine.journal.run_id,
                "encoder_feedback": False,
                "samples": rows,
            }
            (folder / "ui_check.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(json.dumps(result, ensure_ascii=False), flush=True)
        step += 1
        next_step = now + 4

    timer = QTimer()
    timer.timeout.connect(sample)
    timer.start(100)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
