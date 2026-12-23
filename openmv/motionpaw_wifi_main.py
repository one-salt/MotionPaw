# Motion Paw OpenMV H7 + WINC1500 Wi-Fi JPEG camera and P4/P5 gimbal firmware.
#
# The board joins the 2.4 GHz hotspot named in wifi_config.py on the camera.
# Optional STATIC_IP/NETMASK/GATEWAY/DNS bypass DHCP (WINC connect can block on
# some access points). The IDE terminal prints MOTIONPAW_WIFI_READY <IP> <PORT>.
# The Motion Paw desktop connects to that IP/port; robot HTTP control remains
# a separate link.
#
# One request is always six bytes: b"SNAP" + absolute pan + absolute tilt.
# One request yields one newly captured frame. Response: the 18-byte gimbal
# header ">4sIHHIBB" followed by a quality-45 JPEG (MP18) or RGB565 payload
# (MP17, fallback when the JPEG compressor is unavailable). USB firmware is
# unchanged and remains available in motionpaw_follow_main.py.
import gc
import network
import sensor
import time
import usocket
import ustruct
from pyb import Pin, Timer

try:
    from wifi_config import KEY, SSID
except ImportError:
    raise ImportError("缺少 wifi_config.py：请复制 wifi_config.example.py 到 OpenMV 并填写热点凭据")
try:
    from wifi_config import PORT
except ImportError:
    PORT = 8081
try:
    from wifi_config import STATIC_IP
except ImportError:
    STATIC_IP = None
if STATIC_IP:
    try:
        from wifi_config import DNS, GATEWAY, NETMASK
    except ImportError:
        raise ValueError("STATIC_IP 需要同时配置 NETMASK、GATEWAY 和 DNS")

if not KEY or KEY == "PUT_HOTSPOT_PASSWORD_HERE":
    raise ValueError("请在设备本地创建 wifi_config.py 并填写热点凭据")

CENTER = 90
MIN_ANGLE = 30
MAX_ANGLE = 150
REQUEST = b"SNAP"
CLIENT_TIMEOUT_MS = 5000

sensor.reset()
sensor.set_pixformat(sensor.RGB565)
sensor.set_framesize(sensor.QVGA)
sensor.set_auto_whitebal(False)
sensor.skip_frames(time=1500)
gc.collect()

# Preserve the vendor P4/P5 timer driver, physically tested with both axes.
# 50 Hz, 500..2500 us, 30..150 degree working range.
for timer_id in (2, 12, 13, 14, 15):
    try:
        Timer(timer_id).deinit()
    except Exception:
        pass
pan_angle = CENTER
tilt_angle = CENTER
pan_target = CENTER
tilt_target = CENTER
p4 = Pin("P4", Pin.OUT_PP)
p5 = Pin("P5", Pin.OUT_PP)

# P4 PWM: pan.
p4_tim_pluse = Timer(12)
p4_tim_main = Timer(13, freq=50)


def P4_ISR0(t):
    p4.low()
    p4_tim_pluse.deinit()


def P4_ISR(t):
    psr = int(pan_angle * 1000 / 9 + 5000) - 1
    p4.high()
    p4_tim_pluse.init(prescaler=psr, period=23)
    p4_tim_pluse.callback(P4_ISR0)


p4_tim_main.callback(P4_ISR)

# P5 PWM: tilt.
p5_tim_pluse = Timer(14)
p5_tim_main = Timer(15, freq=50)


def P5_ISR0(t):
    p5.low()
    p5_tim_pluse.deinit()


def P5_ISR(t):
    psr = int(tilt_angle * 1000 / 9 + 5000) - 1
    p5.high()
    p5_tim_pluse.init(prescaler=psr, period=23)
    p5_tim_pluse.callback(P5_ISR0)


p5_tim_main.callback(P5_ISR)

print("MOTIONPAW_WIFI_BOOT")
wlan = network.WINC()
if STATIC_IP:
    wlan.ifconfig((STATIC_IP, NETMASK, GATEWAY, DNS))
    print("MOTIONPAW_WIFI_STATIC", wlan.ifconfig())
connected = False
for attempt in range(4):
    print("MOTIONPAW_WIFI_CONNECT", attempt + 1)
    try:
        wlan.connect(SSID, KEY)
    except OSError as exc:
        print("MOTIONPAW_WIFI_CONNECT_ERROR", exc)
    for _ in range(40):
        if wlan.isconnected():
            connected = True
            break
        time.sleep_ms(250)
    if connected:
        break
    time.sleep_ms(500)

if not connected:
    raise OSError("无法连接 2.4 GHz 热点，请检查 SSID、密码和静态 IP 配置")

try:
    ip = wlan.ifconfig()[0]
except Exception:
    ip = wlan.ipconfig("addr4")[0]
print("MOTIONPAW_WIFI_READY", ip, PORT)

sequence = 0
jpeg_enabled = True
last_step = time.ticks_ms()


def recv_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise OSError("client disconnected")
        data.extend(chunk)
    return data


def send_all(sock, data):
    view = memoryview(data)
    sent = 0
    while sent < len(view):
        count = sock.send(view[sent:])
        if count is None or count <= 0:
            raise OSError("WiFi socket write timeout")
        sent += count


def serve_client(sock):
    global sequence, jpeg_enabled, last_step, pan_angle, tilt_angle, pan_target, tilt_target
    while True:
        request = recv_exact(sock, 6)
        if request[:4] != REQUEST:
            raise ValueError("invalid request")
        # Absolute angles; hard work limits protect the two-axis mechanism.
        pan_target = max(MIN_ANGLE, min(MAX_ANGLE, request[4]))
        tilt_target = max(MIN_ANGLE, min(MAX_ANGLE, request[5]))
        now = time.ticks_ms()
        elapsed = time.ticks_diff(now, last_step)
        if elapsed >= 40:
            last_step = now
            step = max(1, min(4, int(min(elapsed, 150) * 25 / 1000)))
            pan_angle += max(-step, min(step, pan_target - pan_angle))
            tilt_angle += max(-step, min(step, tilt_target - tilt_angle))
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
        header = ustruct.pack(
            ">4sIHHIBB", magic, sequence, img.width(), img.height(), len(payload), pan_angle, tilt_angle
        )
        send_all(sock, header)
        send_all(sock, payload)
        gc.collect()


last_announce = time.ticks_ms() - 10000
while True:
    server_sock = None
    client_sock = None
    connected = False
    try:
        server_sock = usocket.socket(usocket.AF_INET, usocket.SOCK_STREAM)
        try:
            server_sock.setsockopt(usocket.SOL_SOCKET, usocket.SO_REUSEADDR, 1)
        except Exception:
            pass
        server_sock.bind([ip, PORT])
        server_sock.listen(1)
        server_sock.settimeout(1.0)
        if time.ticks_diff(time.ticks_ms(), last_announce) >= 10000:
            print("MOTIONPAW_WIFI_WAITING", ip, PORT)
            last_announce = time.ticks_ms()
        client_sock, client_addr = server_sock.accept()
        connected = True
        print("MOTIONPAW_WIFI_CLIENT", client_addr[0])
        client_sock.settimeout(CLIENT_TIMEOUT_MS / 1000)
        serve_client(client_sock)
    except OSError as exc:
        # WINC1500 requires recreating the server socket after a client disconnect;
        # a 1 s accept timeout simply loops here while waiting for the desktop.
        if connected:
            print("MOTIONPAW_WIFI_CLIENT_END", exc)
        else:
            time.sleep_ms(50)
    except Exception as exc:
        # A malformed request or transient sensor error must not kill the camera.
        print("MOTIONPAW_WIFI_FRAME_END", exc)
        time.sleep_ms(50)
    finally:
        if client_sock is not None:
            try:
                client_sock.close()
            except Exception:
                pass
        if server_sock is not None:
            try:
                server_sock.close()
            except Exception:
                pass
        gc.collect()
