# Copy to wifi_config.py on the OpenMV filesystem and fill in local credentials.
# wifi_config.py is ignored by Git.
SSID = "WAVEGO"
KEY = "PUT_HOTSPOT_PASSWORD_HERE"
# Optional TCP port for motionpaw_wifi_main.py; the desktop default is 8081.
PORT = 8081
# Optional fixed IPv4 settings for a laptop-hosted 2.4 GHz hotspot. Use an
# address in the hotspot's subnet that is not already assigned. For Windows
# Mobile Hotspot that is normally 192.168.137.0/24 with the PC at .1.
# Leave STATIC_IP unset to use DHCP.
# STATIC_IP = "192.168.137.99"
# NETMASK = "255.255.255.0"
# GATEWAY = "192.168.137.1"
# DNS = "192.168.137.1"
