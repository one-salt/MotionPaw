# Motion Paw OpenMV USB camera stream firmware
# Deploy as main.py only after backing up the device's current main.py.
# Camera-only: deliberately does not import Pin/Timer and never drives P4/P5.
import sensor
import time
import ustruct
from pyb import USB_VCP

MAGIC = b"MPAW"
REQUEST = b"SNAP"
MAX_JPEG = 262144
usb = USB_VCP()
usb.setinterrupt(-1)
sensor.reset()
sensor.set_pixformat(sensor.RGB565)
sensor.set_framesize(sensor.QVGA)
sensor.set_auto_whitebal(False)
sensor.skip_frames(time=1500)
sequence = 0


def send_all(data):
    view = memoryview(data)
    sent = 0
    while sent < len(view):
        count = usb.send(view[sent:], timeout=500)
        if count <= 0:
            raise OSError("USB VCP write timeout")
        sent += count


while True:
    command = usb.recv(4, timeout=1000)
    if command != REQUEST:
        continue
    img = sensor.snapshot().compress(quality=60)
    payload = img.bytearray()
    size = len(payload)
    if size < 1 or size > MAX_JPEG:
        continue
    sequence += 1
    header = ustruct.pack(">4sIHHI", MAGIC, sequence, img.width(), img.height(), size)
    try:
        send_all(header)
        send_all(payload)
    except OSError:
        # A disconnected host cannot leave the camera blocked on a partial frame.
        time.sleep_ms(100)
