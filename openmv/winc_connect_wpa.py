import network
from wifi_config import KEY, SSID

if not KEY or KEY == "PUT_HOTSPOT_PASSWORD_HERE":
    raise ValueError("请在设备本地创建 wifi_config.py 并填写热点凭据")

print("WPA_CONNECT_START")
wlan = network.WINC()
print("WPA_CONST", wlan.WPA_PSK)
wlan.connect(SSID, key=KEY, security=wlan.WPA_PSK)
print("WPA_CONNECT_RETURNED")
print("CONNECTED", wlan.isconnected())
try:
    print("IFCONFIG", wlan.ifconfig())
except Exception as exc:
    print("IFCONFIG_ERROR", repr(exc))
