# Motion Paw OpenMV combined RGB565 camera and bounded P4/P5 gimbal firmware.
# USB request is SNAP, optionally followed by absolute pan/tilt servo bytes.
# Hard limits are enforced here at 86..94 degrees on both axes.
import sensor
import time
import ustruct
import gc
from pyb import Pin, Timer, USB_VCP

CENTER = 90
MIN_ANGLE = 86
MAX_ANGLE = 94
REQUEST = b"SNAP"
usb = USB_VCP()
usb.setinterrupt(-1)
for timer_id in (12, 13, 14, 15):
    try:
        Timer(timer_id).deinit()
    except Exception:
        pass
p4 = Pin("P4", Pin.OUT_PP)
p5 = Pin("P5", Pin.OUT_PP)
p4.low()
p5.low()
pan_angle = CENTER
tilt_angle = CENTER
pan_target = CENTER
tilt_target = CENTER
p4_pulse = Timer(12)
p4_frame = Timer(13, freq=50)
p5_pulse = Timer(14)
p5_frame = Timer(15, freq=50)

def p4_end(timer):
    p4.low()
    p4_pulse.deinit()

def p4_start(timer):
    pulse = int(pan_angle * 1000 / 9 + 5000) - 1
    p4.high()
    p4_pulse.init(prescaler=pulse, period=23)
    p4_pulse.callback(p4_end)

def p5_end(timer):
    p5.low()
    p5_pulse.deinit()

def p5_start(timer):
    pulse = int(tilt_angle * 1000 / 9 + 5000) - 1
    p5.high()
    p5_pulse.init(prescaler=pulse, period=23)
    p5_pulse.callback(p5_end)

p4_frame.callback(p4_start)
p5_frame.callback(p5_start)

def send_all(data):
    view = memoryview(data)
    sent = 0
    while sent < len(view):
        count = usb.send(view[sent:], timeout=500)
        if count <= 0:
            raise OSError("USB VCP write timeout")
        sent += count

sensor.reset()
sensor.set_pixformat(sensor.RGB565)
sensor.set_framesize(sensor.QVGA)
sensor.set_auto_whitebal(False)
sensor.skip_frames(time=1500)
gc.collect()
sequence = 0
last_step = time.ticks_ms()
while True:
    command = usb.recv(4, timeout=1000)
    if command != REQUEST:
        continue
    extra = usb.recv(2, timeout=20)
    controlled = len(extra) == 2
    if controlled:
        pan_target = max(MIN_ANGLE, min(MAX_ANGLE, extra[0]))
        tilt_target = max(MIN_ANGLE, min(MAX_ANGLE, extra[1]))
    now = time.ticks_ms()
    if time.ticks_diff(now, last_step) >= 100:
        last_step = now
        if pan_angle < pan_target:
            pan_angle += 1
        elif pan_angle > pan_target:
            pan_angle -= 1
        if tilt_angle < tilt_target:
            tilt_angle += 1
        elif tilt_angle > tilt_target:
            tilt_angle -= 1
    img = sensor.snapshot()
    payload = img.bytearray()
    sequence += 1
    if controlled:
        header = ustruct.pack(">4sIHHIBB", b"MP17", sequence, img.width(), img.height(), len(payload), pan_angle, tilt_angle)
    else:
        header = ustruct.pack(">4sIHHI", b"MP16", sequence, img.width(), img.height(), len(payload))
    send_all(header)
    send_all(payload)
