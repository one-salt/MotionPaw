# Motion Paw / OpenMV H7 + WINC1500
# Join the WAVEGO hotspot and print the assigned IP.
# Run this first as a connectivity check. It does not drive servos or stream video.
import network
import time
from wifi_config import KEY, SSID

if not KEY or KEY == "PUT_HOTSPOT_PASSWORD_HERE":
    raise ValueError("请在设备本地创建 wifi_config.py 并填写热点凭据")

print("Initializing WINC1500...")
wlan = network.WINC()
print("Connecting to", SSID)
wlan.connect(SSID, KEY)

for _ in range(30):
    if wlan.isconnected():
        break
    time.sleep_ms(500)

if not wlan.isconnected():
    print("WIFI_FAILED")
    raise OSError("无法连接 WAVEGO 热点，请检查 WINC1500、密码和 2.4 GHz 信号")

print("WIFI_CONNECTED")
print("IP:", wlan.ipconfig("addr4")[0])
print("Gateway:", wlan.ipconfig("gw4")[0])
