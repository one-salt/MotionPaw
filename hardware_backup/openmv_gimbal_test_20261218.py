# Motion Paw OpenMV isolated gimbal test firmware
# P4 pan and P5 tilt only. Each axis is hard limited to 86..94 degrees.
# USB VCP commands: PAN <integer>\n, TILT <integer>\n, STATUS\n
import time
from pyb import Pin, Timer, USB_VCP

MIN_ANGLE = 86
MAX_ANGLE = 94
CENTER = 90
usb = USB_VCP()
usb.setinterrupt(-1)
p4 = Pin('P4', Pin.OUT_PP)
p5 = Pin('P5', Pin.OUT_PP)
pan_angle = CENTER
tilt_angle = CENTER
pan_target = CENTER
tilt_target = CENTER
rx = bytearray()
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

def reply(text):
    try:
        usb.send((text + '\n').encode(), timeout=500)
    except OSError:
        pass

def handle_line(line):
    global pan_target, tilt_target
    parts = line.decode().strip().upper().split()
    if parts == ['STATUS']:
        reply('STATUS PAN=%d/%d TILT=%d/%d LIMIT=%d..%d' % (pan_angle, pan_target, tilt_angle, tilt_target, MIN_ANGLE, MAX_ANGLE))
        return
    if len(parts) != 2 or parts[0] not in ('PAN', 'TILT'):
        reply('ERR use PAN/TILT angle or STATUS')
        return
    try:
        angle = int(parts[1])
    except ValueError:
        reply('ERR angle must be integer')
        return
    angle = max(MIN_ANGLE, min(MAX_ANGLE, angle))
    if parts[0] == 'PAN':
        pan_target = angle
        reply('ACK PAN target=%d' % pan_target)
    else:
        tilt_target = angle
        reply('ACK TILT target=%d' % tilt_target)

last_step = time.ticks_ms()
while True:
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
    data = usb.recv(64, timeout=5)
    if data:
        rx.extend(data)
        while True:
            newline = rx.find(b'\n')
            if newline < 0:
                if len(rx) > 64:
                    rx = bytearray()
                break
            line = bytes(rx[:newline])
            rx = rx[newline + 1:]
            handle_line(line)
