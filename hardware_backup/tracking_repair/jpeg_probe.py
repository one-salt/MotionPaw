# Motion Paw OpenMV combined RGB565 camera and bounded P4/P5 gimbal firmware.
# USB request is SNAP, optionally followed by absolute pan/tilt servo bytes.
# Hard limits match the vendor's 30..150 degree working range.
import sensor
import time
import ustruct
import gc
from pyb import Pin, Timer, USB_VCP

CENTER = 90
MIN_ANGLE = 30
MAX_ANGLE = 150
REQUEST = b"SNAP"
usb = USB_VCP()
usb.setinterrupt(3)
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

for i in range(20):
 img=sensor.snapshot()
 try:
  j=img.compress(quality=40)
  print(i,j.size(),gc.mem_free())
 except Exception as e:
  print(type(e).__name__,str(e))
