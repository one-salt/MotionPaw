import time

import cv2
import numpy as np
import pytest

from motionpaw.media import open_source
from motionpaw.openmv import (
    CONTROL_REQUEST,
    GIMBAL_HEADER,
    HEADER,
    MAGIC,
    MAGIC_JPEG_GIMBAL,
    MAGIC_RGB565,
    MAGIC_RGB565_GIMBAL,
    OpenMVCapture,
)


class FakeSerial:
    def __init__(self, _port, **_kwargs):
        ok, encoded = cv2.imencode(".jpg", np.full((32, 48, 3), (20, 100, 220), np.uint8))
        assert ok
        self.jpeg = encoded.tobytes()
        self.frames = []
        self.is_open = False
        self.dtr = True
        self.dsrdtr = True
        self.port = None
        self.writes = []
        self.queue = bytearray()

    def open(self):
        self.is_open = True

    def write(self, data):
        self.writes.append(bytes(data))
        if bytes(data) == b"SNAP":
            capture_id = len(self.frames) + 1
            self.frames.append(capture_id)
            self.queue.extend(HEADER.pack(MAGIC, capture_id, 48, 32, len(self.jpeg)))
            self.queue.extend(self.jpeg)
        return len(data)

    def read(self, size):
        if not self.queue:
            time.sleep(0.001)
            return b""
        take = min(size, len(self.queue))
        out = bytes(self.queue[:take])
        del self.queue[:take]
        return out

    def close(self):
        self.is_open = False


class RawSerial(FakeSerial):
    def write(self, data):
        self.writes.append(bytes(data))
        if bytes(data) == b"SNAP":
            capture_id = len(self.frames) + 1
            self.frames.append(capture_id)
            rgb = np.zeros((24, 32, 3), dtype=np.uint8)
            rgb[:, :16] = (0, 0, 255)
            packed = cv2.cvtColor(rgb, cv2.COLOR_BGR2BGR565)
            raw = packed.tobytes()
            self.queue.extend(HEADER.pack(MAGIC_RGB565, capture_id, 32, 24, len(raw)))
            self.queue.extend(raw)
        return len(data)


def test_openmv_request_returns_decoded_fresh_frame():
    cap = OpenMVCapture("COM7", serial_factory=FakeSerial)
    try:
        ok, frame = cap.read()
        assert ok and frame.shape == (32, 48, 3)
        assert cap.last_capture_id == 1
        assert cap.serial.writes == [b"SNAP"]
        ok, _ = cap.read()
        assert ok and cap.last_capture_id == 2
    finally:
        cap.release()
    assert not cap.isOpened()


def test_openmv_decodes_raw_rgb565_frame():
    cap = OpenMVCapture("COM7", serial_factory=RawSerial)
    try:
        ok, frame = cap.read()
        assert ok and frame.shape == (24, 32, 3)
        assert frame[:, :16, 2].mean() > 240
        assert frame[:, :16, 0].mean() < 10
    finally:
        cap.release()


def test_openmv_rejects_repeated_capture_id():
    class Repeated(FakeSerial):
        def write(self, data):
            self.writes.append(bytes(data))
            self.queue.extend(HEADER.pack(MAGIC, 1, 48, 32, len(self.jpeg)))
            self.queue.extend(self.jpeg)
            return len(data)

    cap = OpenMVCapture("COM7", serial_factory=Repeated)
    try:
        assert cap.read()[0]
        with pytest.raises(ValueError, match="序号未递增"):
            cap.read()
    finally:
        cap.release()


def test_openmv_rejects_raw_size_mismatch():
    class BadRaw(RawSerial):
        def write(self, data):
            self.writes.append(bytes(data))
            self.queue.extend(HEADER.pack(MAGIC_RGB565, 1, 32, 24, 12))
            self.queue.extend(bytes(12))
            return len(data)

    cap = OpenMVCapture("COM7", serial_factory=BadRaw)
    try:
        with pytest.raises(ValueError, match="RGB565"):
            cap.read()
    finally:
        cap.release()


def test_openmv_gimbal_control_is_sent_with_frame_and_acknowledged():
    class Controlled(RawSerial):
        def write(self, data):
            self.writes.append(bytes(data))
            assert data[:4] == b"SNAP"
            capture_id = len(self.frames) + 1
            self.frames.append(capture_id)
            rgb = np.zeros((24, 32, 3), dtype=np.uint8)
            packed = cv2.cvtColor(rgb, cv2.COLOR_BGR2BGR565)
            raw = packed.tobytes()
            pan, tilt = (data[4], data[5]) if len(data) == CONTROL_REQUEST.size else (90, 90)
            self.queue.extend(
                GIMBAL_HEADER.pack(MAGIC_RGB565_GIMBAL, capture_id, 32, 24, len(raw), pan, tilt)
            )
            self.queue.extend(raw)
            return len(data)

    cap = OpenMVCapture("COM7", serial_factory=Controlled)
    try:
        ok, _ = cap.read()
        assert ok and cap.supports_gimbal is True
        cap.set_gimbal(94, 86)
        ok, frame = cap.read()
        assert ok and frame.shape == (24, 32, 3)
        assert cap.serial.writes == [b"SNAP", CONTROL_REQUEST.pack(b"SNAP", 94, 86)]
        assert cap.gimbal_angles == (94, 86)
    finally:
        cap.release()


def test_openmv_gimbal_angles_must_be_servo_degrees():
    cap = OpenMVCapture("COM7", serial_factory=FakeSerial)
    try:
        with pytest.raises(ValueError, match="0..180"):
            cap.set_gimbal(181, 90)
    finally:
        cap.release()


def test_openmv_source_requires_serial_port():
    with pytest.raises(ValueError, match="COM7"):
        open_source("openmv:")


def test_jpeg_gimbal_protocol_negotiates_then_sends_angles():
    class JpegControlled(FakeSerial):
        def write(self, data):
            self.writes.append(bytes(data))
            capture_id = len(self.frames) + 1
            self.frames.append(capture_id)
            pan, tilt = data[4:6] if len(data) == 6 else (90, 90)
            self.queue.extend(
                GIMBAL_HEADER.pack(MAGIC_JPEG_GIMBAL, capture_id, 48, 32, len(self.jpeg), pan, tilt)
            )
            self.queue.extend(self.jpeg)
            return len(data)

    cap = OpenMVCapture("COM7", serial_factory=JpegControlled)
    try:
        cap.set_gimbal(120, 60)
        assert cap.read()[0]
        assert cap.serial.writes == [b"SNAP"]
        ok, frame = cap.read()
        assert ok and frame.shape == (32, 48, 3)
        assert cap.serial.writes[-1] == CONTROL_REQUEST.pack(b"SNAP", 120, 60)
        assert cap.gimbal_angles == (120, 60)
    finally:
        cap.release()
