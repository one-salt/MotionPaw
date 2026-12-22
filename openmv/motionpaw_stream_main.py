# Motion Paw OpenMV USB raw RGB565 diagnostic stream
import sensor
import time
import ustruct
import gc
from pyb import Pin, Timer, USB_VCP

MAGIC = b"MP16"
REQUEST = b"SNAP"
usb = USB_VCP()
usb.setinterrupt(-1)
for timer_id in (12, 13, 14, 15):
    try:
        Timer(timer_id).deinit()
    except Exception:
        pass
for pin_name in ("P4", "P5"):
    try:
        Pin(pin_name, Pin.OUT_PP).low()
    except Exception:
        pass
gc.collect()
sensor.reset()
sensor.set_pixformat(sensor.RGB565)
sensor.set_framesize(sensor.QVGA)
sensor.set_auto_whitebal(False)
sensor.skip_frames(time=1500)
gc.collect()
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
    gc.collect()
    img = sensor.snapshot()
    payload = img.bytearray()
    size = len(payload)
    sequence += 1
    header = ustruct.pack(">4sIHHI", MAGIC, sequence, img.width(), img.height(), size)
    send_all(header)
    send_all(payload)
