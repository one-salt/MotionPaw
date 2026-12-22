"""Probe the camera and start main.py only when an idle REPL is confirmed."""

import sys
import time

import serial

from motionpaw.openmv import OpenMVCapture


def ensure_running(port):
    capture = OpenMVCapture(port, timeout=1.5)
    try:
        if capture.read()[0]:
            return
    except (TimeoutError, ValueError):
        pass
    finally:
        capture.release()
    with serial.Serial(port, 115200, timeout=0.2) as connection:
        connection.write(b"\x02\x15\r\n")
        time.sleep(0.4)
        reply = connection.read(8000)
        if b">>>" not in reply:
            raise RuntimeError("OpenMV 未响应，未自动中断或复位设备。请检查连接与固件。")
        connection.write(b'exec(open("main.py").read())\r\n')
        time.sleep(2)
    capture = OpenMVCapture(port, timeout=2)
    try:
        if not capture.read()[0]:
            raise RuntimeError("OpenMV 启动后没有返回有效图像")
    finally:
        capture.release()


if __name__ == "__main__":
    ensure_running(sys.argv[1] if len(sys.argv) > 1 else "COM7")
