# WINC1500 scan-only diagnostic. No connect and no servo control.
import network
import time

print("WINC_DIAGNOSTIC_START")
wlan = network.WINC()
try:
    print("FW", wlan.fw_version())
except Exception as exc:
    print("FW_ERROR", repr(exc))
try:
    networks = wlan.scan()
    print("SCAN_COUNT", len(networks))
    for item in networks:
        print("SCAN", item)
except Exception as exc:
    print("SCAN_ERROR", repr(exc))
print("WINC_DIAGNOSTIC_END")
