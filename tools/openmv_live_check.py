"""Visible real-camera tracking check. Leaves the desktop open after recording."""

import json
import time
from pathlib import Path

from PySide6.QtCore import QTimer

from motionpaw.core import ROOT, settings
from motionpaw.desktop import STYLE, QApplication, Window


def main():
    app = QApplication([])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = Window(settings(), ROOT / "runs", "openmv:COM7")
    window.show()
    started = time.monotonic()
    rows = []
    enabled = False
    folder = Path(ROOT) / "reports" / "gimbal"

    def sample():
        nonlocal enabled
        snapshot = window.engine.output
        if not snapshot:
            return
        if not enabled and snapshot.get("image") is not None:
            window.follow_button.click()
            enabled = True
        rows.append(
            {
                "elapsed": round(time.monotonic() - started, 2),
                "rate": snapshot.get("rate"),
                "age": snapshot.get("age"),
                "status": snapshot.get("track_status"),
                "setpoint_ack": snapshot.get("hardware_gimbal_angles"),
                "target": snapshot["track_target"].source if snapshot.get("track_target") else None,
                "error": snapshot.get("error"),
            }
        )
        if time.monotonic() - started >= 60:
            timer.stop()
            window.grab().save(str(folder / "desktop_final.png"))
            (folder / "live_check.json").write_text(
                json.dumps(
                    {
                        "source": "real OpenMV COM7",
                        "mechanical_encoder_feedback": False,
                        "run_id": window.engine.journal.run_id,
                        "samples": rows,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

    timer = QTimer()
    timer.timeout.connect(sample)
    timer.start(100)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
