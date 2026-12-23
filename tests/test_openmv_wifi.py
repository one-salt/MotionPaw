import socket
import threading
import time

import cv2
import numpy as np
import pytest

from motionpaw.media import open_source
from motionpaw.openmv import (
    CONTROL_REQUEST,
    GIMBAL_HEADER,
    MAGIC_JPEG,
    MAGIC_JPEG_GIMBAL,
    MAGIC_RGB565_GIMBAL,
    OpenMVNetworkCapture,
    tcp_endpoint,
)


def jpeg_frame():
    image = np.full((32, 48, 3), (20, 100, 220), dtype=np.uint8)
    ok, encoded = cv2.imencode(".jpg", image)
    assert ok
    return encoded.tobytes()


def reply(magic, capture_id, width, height, payload, pan=90, tilt=90):
    header = GIMBAL_HEADER.pack(magic, capture_id, width, height, len(payload), pan, tilt)
    return header + payload


def recv_exact(conn, size):
    data = bytearray()
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise EOFError
        data.extend(chunk)
    return bytes(data)


class FakeTcpCamera:
    """One-client TCP responder. ``handler(request, index)`` returns reply bytes or None."""

    def __init__(self, handler):
        self.handler = handler
        self.requests = []
        self.errors = []
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.listener.settimeout(3.0)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            conn, _ = self.listener.accept()
        except OSError as exc:
            self.errors.append(exc)
            return
        try:
            with conn:
                conn.settimeout(3.0)
                while True:
                    try:
                        request = recv_exact(conn, CONTROL_REQUEST.size)
                    except (EOFError, OSError):
                        break
                    self.requests.append(request)
                    answer = self.handler(request, len(self.requests))
                    if answer is None:
                        break
                    conn.sendall(answer)
        except Exception as exc:  # surfaced by close() for the test that caused it
            self.errors.append(exc)
        finally:
            self.listener.close()

    def close(self):
        self.listener.close()
        self.thread.join(timeout=4.0)
        assert not self.thread.is_alive(), "fake camera thread did not stop"
        assert not self.errors, self.errors


def test_wifi_capture_requests_decodes_jpeg_and_round_trips_gimbal():
    jpeg = jpeg_frame()
    camera = FakeTcpCamera(
        lambda req, n: reply(MAGIC_JPEG_GIMBAL, n, 48, 32, jpeg, req[4], req[5])
    )
    try:
        cap = open_source(f"openmv:tcp:127.0.0.1:{camera.port}")
        try:
            assert isinstance(cap, OpenMVNetworkCapture)
            assert cap.supports_gimbal is True
            ok, frame = cap.read()
            assert ok and frame.shape == (32, 48, 3)
            assert cap.gimbal_angles == (90, 90)
            assert cap.last_capture_id == 1
            cap.set_gimbal(120, 60)
            ok, frame = cap.read()
            assert ok and frame.shape == (32, 48, 3)
            assert camera.requests == [
                CONTROL_REQUEST.pack(b"SNAP", 90, 90),
                CONTROL_REQUEST.pack(b"SNAP", 120, 60),
            ]
            assert cap.gimbal_angles == (120, 60)
            assert cap.last_capture_id == 2
        finally:
            cap.release()
        assert not cap.isOpened()
    finally:
        camera.close()


def test_wifi_capture_decodes_rgb565_fallback():
    image = np.zeros((24, 32, 3), dtype=np.uint8)
    image[:, :16] = (0, 0, 255)
    raw = cv2.cvtColor(image, cv2.COLOR_BGR2BGR565).tobytes()
    camera = FakeTcpCamera(
        lambda req, n: reply(MAGIC_RGB565_GIMBAL, n, 32, 24, raw, req[4], req[5])
    )
    cap = OpenMVNetworkCapture("127.0.0.1", camera.port)
    try:
        ok, frame = cap.read()
        assert ok and frame.shape == (24, 32, 3)
        assert frame[:, :16, 2].mean() > 240
        assert frame[:, :16, 0].mean() < 10
    finally:
        cap.release()
        camera.close()


def test_wifi_capture_rejects_repeated_capture_id():
    jpeg = jpeg_frame()
    camera = FakeTcpCamera(
        lambda req, n: reply(MAGIC_JPEG_GIMBAL, 1, 48, 32, jpeg, req[4], req[5])
    )
    cap = OpenMVNetworkCapture("127.0.0.1", camera.port)
    try:
        assert cap.read()[0]
        with pytest.raises(ValueError, match="序号未递增"):
            cap.read()
    finally:
        cap.release()
        camera.close()


def test_wifi_capture_rejects_non_gimbal_magic():
    jpeg = jpeg_frame()
    camera = FakeTcpCamera(lambda req, n: reply(MAGIC_JPEG, n, 48, 32, jpeg))
    cap = OpenMVNetworkCapture("127.0.0.1", camera.port)
    try:
        with pytest.raises(ValueError, match="Wi-Fi 图像帧头无效"):
            cap.read()
    finally:
        cap.release()
        camera.close()


def test_wifi_capture_times_out_without_completing_a_frame():
    camera = FakeTcpCamera(lambda req, n: time.sleep(1.0))
    cap = OpenMVNetworkCapture("127.0.0.1", camera.port, timeout=0.4)
    try:
        with pytest.raises(TimeoutError, match="Wi-Fi 图像响应超时"):
            cap.read()
    finally:
        cap.release()
        camera.close()


def test_wifi_capture_requires_valid_servo_degrees():
    camera = FakeTcpCamera(lambda req, n: None)
    cap = OpenMVNetworkCapture("127.0.0.1", camera.port)
    try:
        with pytest.raises(ValueError, match="0..180"):
            cap.set_gimbal(181, 90)
    finally:
        cap.release()
        camera.close()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("192.168.4.5", ("192.168.4.5", 8081)),
        ("192.168.4.5:9000", ("192.168.4.5", 9000)),
        ("tcp:192.168.4.5:8081", ("192.168.4.5", 8081)),
        (" openmv.local ", ("openmv.local", 8081)),
    ],
)
def test_tcp_endpoint_parses_host_and_port(text, expected):
    assert tcp_endpoint(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "tcp:",
        "192.168.4.5:",
        ":8081",
        "192.168.4.5:abc",
        "192.168.4.5:0",
        "192.168.4.5:65536",
        "bad host",
    ],
)
def test_tcp_endpoint_rejects_invalid_address(text):
    with pytest.raises(ValueError):
        tcp_endpoint(text)


def test_cli_forwards_openmv_wifi_source(monkeypatch, tmp_path):
    import motionpaw.desktop as desktop
    from motionpaw.__main__ import main

    calls = []

    def fake_launch(config, out, source, robot_endpoint=None):
        calls.append((config, out, source, robot_endpoint))
        return 0

    monkeypatch.setattr(desktop, "launch", fake_launch)
    assert main(["--openmv-wifi", "192.168.4.5:8081", "--out", str(tmp_path)]) == 0
    assert calls[0][2] == "openmv:tcp:192.168.4.5:8081"
    assert calls[0][3] is None
    with pytest.raises(SystemExit):
        main(["--openmv-wifi", "192.168.4.5:8081", "--openmv", "COM7"])


def test_desktop_wifi_fields_build_tcp_source(tmp_path):
    from PySide6.QtWidgets import QApplication

    from motionpaw.core import settings
    from motionpaw.desktop import Window

    app = QApplication.instance() or QApplication([])
    window = Window(settings(), tmp_path)
    try:
        sources = []
        window.change = sources.append
        assert window.openmv_wifi_host.text() == ""
        assert window.openmv_wifi_port.value() == 8081
        window.openmv_wifi.click()
        assert "Wi-Fi" in window.hint.text()
        window.openmv_wifi_host.setText("192.168.4.5")
        window.openmv_wifi_port.setValue(9000)
        window.openmv_wifi.click()
        assert sources == ["openmv:tcp:192.168.4.5:9000"]
        window.openmv_wifi_host.setText("192.168.11.1:8081")
        window.openmv_wifi.click()
        assert sources[-1] == "openmv:tcp:192.168.11.1:8081"
        app.processEvents()
    finally:
        window.close()


def test_wifi_source_reconnects_after_transient_read_timeout(monkeypatch):
    import motionpaw.runtime as runtime
    from motionpaw.runtime import Source

    class FlakyCapture:
        def __init__(self, fail_after=None):
            self.gimbal_angles = (105, 75)
            self.requested_gimbal = self.gimbal_angles
            self.fail_after = fail_after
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
            return True, np.zeros((240, 320, 3), dtype=np.uint8)

        def release(self):
            self.released = True

    first = FlakyCapture(fail_after=1)
    second = FlakyCapture()
    captures = iter([first, second])

    def fake_open(_source):
        return next(captures)

    monkeypatch.setattr(runtime, "open_source", fake_open)
    source = Source(
        "sim", 1, lambda: int(time.monotonic() * 1000), lambda: 1, 300
    )
    source.source = "openmv:tcp:127.0.0.1:8081"
    source.live_interval_ms = 40
    worker = threading.Thread(target=source.capture, daemon=True)
    frames = []
    worker.start()
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and len(frames) < 2:
            item = source.raw.take()
            if item is None:
                time.sleep(0.005)
            else:
                frames.append(item)
    finally:
        source.close()
        worker.join(timeout=3)

    assert not worker.is_alive()
    assert [item[1] for item in frames][:2] == [1, 2]
    assert source.error == ""
    assert source.reconnects == 1
    assert first.released is True
    # Reconnecting must keep the last reported servo pose rather than sending
    # the new socket's default 90/90 on its first SNAP request.
    assert second.requested_gimbal == (105, 75)

def test_cli_auto_discovers_robot_endpoint(monkeypatch, tmp_path):
    import motionpaw.desktop as desktop
    import motionpaw.robot as robot
    from motionpaw.__main__ import main

    calls = []

    def fake_launch(config, out, source, robot_endpoint=None):
        calls.append((config, out, source, robot_endpoint))
        return 0

    monkeypatch.setattr(desktop, "launch", fake_launch)
    monkeypatch.setattr(robot, "discover_wavego", lambda: "192.168.137.49")
    assert main(["--openmv-wifi", "192.168.137.99:8081", "--robot", "auto", "--out", str(tmp_path)]) == 0
    assert calls[0][2] == "openmv:tcp:192.168.137.99:8081"
    assert calls[0][3] == "http:192.168.137.49"
