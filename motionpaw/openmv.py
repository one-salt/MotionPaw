"""Request/response JPEG or RGB565 capture over OpenMV USB VCP."""

import struct
import time

import cv2
import numpy as np

MAGIC_JPEG = b"MPAW"
MAGIC_RGB565 = b"MP16"
MAGIC_RGB565_GIMBAL = b"MP17"
MAGIC_JPEG_GIMBAL = b"MP18"
MAGIC = MAGIC_JPEG  # Backward-compatible name for JPEG packet tests and older firmware.
MAGICS = (MAGIC_JPEG, MAGIC_RGB565, MAGIC_RGB565_GIMBAL, MAGIC_JPEG_GIMBAL)
REQUEST = b"SNAP"
HEADER = struct.Struct(">4sIHHI")
GIMBAL_HEADER = struct.Struct(">4sIHHIBB")
CONTROL_REQUEST = struct.Struct(">4sBB")
MAX_JPEG = 262_144
MAX_RGB565 = 640 * 480 * 2


class OpenMVCapture:
    """OpenCV-compatible camera source. Each read requests exactly one fresh frame."""

    def __init__(self, port, serial_factory=None, timeout=0.8):
        if serial_factory is None:
            try:
                import serial
            except ImportError as exc:
                raise RuntimeError("OpenMV USB 输入需要 pyserial，请运行 setup.cmd") from exc
            serial_factory = serial.Serial
        self.timeout = timeout
        self.serial = serial_factory(None, baudrate=115200, timeout=0.05, write_timeout=0.2)
        self.serial.dtr = True
        self.serial.dsrdtr = False
        self.serial.port = port
        self.serial.open()
        self.last_capture_id = -1
        self.gimbal_angles = None
        self.requested_gimbal = None
        self.supports_gimbal = None
        self.closed = False

    def set_gimbal(self, pan, tilt):
        """Set absolute servo degrees. The device firmware enforces its own hard limits."""
        pan, tilt = int(pan), int(tilt)
        if not 0 <= pan <= 180 or not 0 <= tilt <= 180:
            raise ValueError("云台角度必须在 0..180 度")
        self.requested_gimbal = (pan, tilt)

    def isOpened(self):
        return not self.closed and bool(self.serial.is_open)

    def get(self, _property):
        return 0.0

    def set(self, _property, _value):
        return False

    def _read_exact(self, size, deadline):
        chunks = bytearray()
        while len(chunks) < size:
            if time.monotonic() >= deadline:
                raise TimeoutError("OpenMV 图像响应超时")
            part = self.serial.read(size - len(chunks))
            if part:
                chunks.extend(part)
        return bytes(chunks)

    def _read_header(self, deadline):
        window = bytearray()
        longest = max(map(len, MAGICS))
        while time.monotonic() < deadline:
            b = self.serial.read(1)
            if not b:
                continue
            window += b
            if len(window) > longest:
                del window[:-longest]
            magic = next((item for item in MAGICS if bytes(window).endswith(item)), None)
            if magic is not None:
                header_size = (
                    GIMBAL_HEADER.size
                    if magic in (MAGIC_RGB565_GIMBAL, MAGIC_JPEG_GIMBAL)
                    else HEADER.size
                )
                rest = self._read_exact(header_size - len(magic), deadline)
                return magic + rest
        raise TimeoutError("未收到 OpenMV 图像帧头")

    def read(self):
        if not self.isOpened():
            return False, None
        started = time.monotonic()
        request = (
            CONTROL_REQUEST.pack(b"SNAP", *self.requested_gimbal)
            if self.requested_gimbal is not None and self.supports_gimbal is True
            else REQUEST
        )
        self.serial.write(request)
        deadline = started + self.timeout
        header = self._read_header(deadline)
        magic = header[:4]
        if magic in (MAGIC_RGB565_GIMBAL, MAGIC_JPEG_GIMBAL):
            _, capture_id, width, height, size, pan, tilt = GIMBAL_HEADER.unpack(header)
            self.gimbal_angles = (pan, tilt)
            self.supports_gimbal = True
        else:
            _, capture_id, width, height, size = HEADER.unpack(header)
            self.supports_gimbal = False
        if magic not in MAGICS or not (1 <= width <= 640 and 1 <= height <= 480):
            raise ValueError("OpenMV 图像帧头无效")
        jpeg = magic in (MAGIC_JPEG, MAGIC_JPEG_GIMBAL)
        max_size = MAX_JPEG if jpeg else MAX_RGB565
        if not 1 <= size <= max_size:
            raise ValueError("OpenMV 图像长度超出限制")
        if capture_id <= self.last_capture_id:
            raise ValueError("OpenMV 采集序号未递增")
        payload = self._read_exact(size, deadline)
        if jpeg:
            frame = cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)
        else:
            expected = width * height * 2
            if size != expected:
                raise ValueError("OpenMV RGB565 字节数与图像尺寸不符")
            packed = np.frombuffer(payload, dtype=np.uint8).reshape(height, width, 2)
            frame = cv2.cvtColor(packed, cv2.COLOR_BGR5652BGR)
        if frame is None or frame.shape[1] != width or frame.shape[0] != height:
            raise ValueError("OpenMV 图像解码或尺寸校验失败")
        self.last_capture_id = capture_id
        return True, frame

    def release(self):
        if not self.closed:
            self.closed = True
            self.serial.close()
