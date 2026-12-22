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
sensor.reset()
sensor.set_pixformat(sensor.RGB565)
sensor.set_framesize(sensor.QVGA)
sensor.set_auto_whitebal(False)
sensor.skip_frames(time=1500)
gc.collect()

# Hardware PWM on the board-reported alternate functions PB10/PB11 TIM2.
# 50 Hz, 500..2500 us, matching the vendor servo pulse calibration.
for timer_id in (2, 12, 13, 14, 15):
    try:
        Timer(timer_id).deinit()
    except Exception:
        pass
pan_angle = CENTER
tilt_angle = CENTER
pan_target = CENTER
tilt_target = CENTER
p4=Pin('P4',Pin.OUT_PP)
p5=Pin('P5',Pin.OUT_PP)
# P4引脚PWM控制底盘舵机定时器初始化配置=============================
p4_tim_pluse = Timer(12)
p4_tim_main = Timer(13, freq=50)


def P4_ISR0(t):
    p4.low()
    p4_tim_pluse.deinit()


def P4_ISR(t):
    psr = int(pan_angle*1000/9+5000) - 1
    p4.high()
    p4_tim_pluse.init(prescaler=psr, period=23)
    p4_tim_pluse.callback(P4_ISR0)


p4_tim_main.callback(P4_ISR)
# ===========================================================

# P5引脚PWM控制底盘舵机定时器初始化配置=============================
p5_tim_pluse = Timer(14)
p5_tim_main = Timer(15, freq=50)


def P5_ISR0(t):
    p5.low()
    p5_tim_pluse.deinit()


def P5_ISR(t):
    psr = int(tilt_angle*1000/9+5000) - 1
    p5.high()
    p5_tim_pluse.init(prescaler=psr, period=23)
    p5_tim_pluse.callback(P5_ISR0)


p5_tim_main.callback(P5_ISR)
# ===========================================================

pan_pwm=None
tilt_pwm=None
def write_servo(channel,angle):
    pass

def send_all(data):
    view = memoryview(data)
    sent = 0
    while sent < len(view):
        count = usb.send(view[sent:], timeout=500)
        if count <= 0:
            raise OSError("USB VCP write timeout")
        sent += count

sequence = 0
jpeg_enabled = True
last_step = time.ticks_ms()
pending = bytearray()
while True:
    chunk = usb.recv(64, timeout=10)
    if chunk:
        pending.extend(chunk)
    start = pending.find(REQUEST)
    if start < 0:
        pending = pending[-3:]
        continue
    if start:
        pending = pending[start:]
    if len(pending) < 6:
        extra = usb.recv(6 - len(pending), timeout=4)
        if extra:
            pending.extend(extra)
    extra = pending[4:6]
    pending = pending[6 if len(pending) >= 6 else 4:]
    controlled = len(extra) == 2
    if controlled:
        pan_target = max(MIN_ANGLE, min(MAX_ANGLE, extra[0]))
        tilt_target = max(MIN_ANGLE, min(MAX_ANGLE, extra[1]))
    now = time.ticks_ms()
    elapsed = time.ticks_diff(now, last_step)
    if elapsed >= 40:
        last_step = now
        step = max(1, min(4, int(min(elapsed, 150) * 25 / 1000)))
        pan_angle += max(-step, min(step, pan_target - pan_angle))
        tilt_angle += max(-step, min(step, tilt_target - tilt_angle))
        write_servo(pan_pwm, pan_angle)
        write_servo(tilt_pwm, tilt_angle)
    img = sensor.snapshot()
    magic = b"MP17"
    if jpeg_enabled:
        try:
            img.compress(quality=45)
            magic = b"MP18"
        except Exception:
            # A compatible board can lack a working JPEG compressor. Keep RGB.
            jpeg_enabled = False
            img = sensor.snapshot()
    payload = img.bytearray()
    sequence += 1
    header = ustruct.pack(">4sIHHIBB", magic, sequence, img.width(), img.height(), len(payload), pan_angle, tilt_angle)
    try:
        send_all(header)
        send_all(payload)
    except OSError:
        # A desktop restart must not kill the camera program. Drop stale control.
        pan_target, tilt_target = pan_angle, tilt_angle
        pending = bytearray()
    gc.collect()
