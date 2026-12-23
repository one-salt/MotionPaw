# OpenMV Wi-Fi hardware validation record

Date: 2026-12-22 (Asia/Shanghai)

## Result

OpenMV H7 + WINC1500 streams fresh 320×240 JPEG frames to the PC over a laptop-hosted **2.4 GHz** Wi-Fi hotspot. The path was tested end to end on the physical board, not just with host-side protocol mocks. The camera-only bench test was run first, with no robot dog on the hotspot. Later on 2026-12-22 the dog was configured by USB as AP+STA and joined the same hotspot as `192.168.137.202`; its HTTP and reset persistence are recorded in [WAVEGO_WIFI.md](WAVEGO_WIFI.md). After OpenMV was powered again, a desktop run was connected to both `--openmv-wifi 192.168.137.99:8081` and `--robot http:192.168.137.202`: it showed live camera analysis while the physical robot answered the app's STOP commands (hardware ACK). No deliberate movement command was part of that check.

## Hardware and link

- Camera: OpenMV Cam H7 (reported as `OpenMV4 with STM32H743`), OpenMV v4.8.1, MicroPython v1.26.0-77.
- Network co-processor: WINC1500, firmware 19.7.6.19.6.1.1377184.
- Host AP: Windows Mobile Hotspot, 2.4 GHz, WPA2-Personal, SSID `MotionPaw-Link`. The initial OpenMV bench test shared Ethernet over WLAN. The later dog-join verification shared an active 5 GHz Wi-Fi upstream (`Tsinghua-Secure`) while the physical WLAN remained associated and the 2.4 GHz hotspot stayed on; the robot got `192.168.137.202` through it.
- Board address: static `192.168.137.99/24`, gateway/DNS `192.168.137.1`, TCP port `8081`.
- In the initial Ethernet-upstream test the laptop's physical WLAN reported Disconnected while the Mobile Hotspot was on; the hidden Wi-Fi Direct virtual adapter owned `192.168.137.1`. WinRT reported `OperationalState=On ClientCount=0` even while the board answered pings; ClientCount alone is not proof that the client is absent. With a Wi-Fi upstream the physical WLAN stays connected to the 5 GHz network while Wi-Fi Direct carries the 2.4 GHz hotspot; WinRT then reported `ClientCount=1` for the robot dog.

## What was verified

1. `wlan.ifconfig((STATIC_IP, NETMASK, GATEWAY, DNS))` followed by `wlan.connect(SSID, KEY)` returned successfully. The DHCP-only board script had blocked inside the WINC connect call.
2. Board output after configuration refresh:
   `MOTIONPAW_WIFI_BOOT` → `MOTIONPAW_WIFI_STATIC ('192.168.137.99', '255.255.255.0', '192.168.137.1', '192.168.137.1')` → `MOTIONPAW_WIFI_CONNECT 1` → `MOTIONPAW_WIFI_READY 192.168.137.99 8081` → `MOTIONPAW_WIFI_WAITING 192.168.137.99 8081`.
3. PC `ping 192.168.137.99`: replies with TTL 128 in roughly 2–4 ms (additional post-reboot checks 2–14 ms).
4. `.venv\Scripts\python.exe -E -s -m tools.openmv_wifi_probe 192.168.137.99:8081 --frames 5 --timeout 12 --save <file>`: five JPEG frames, sequence IDs 1–5, gimbal angles (90°, 90°), 0.17 s elapsed ≈ 29.1 fps. The saved 10,744-byte JPEG was opened and showed real camera scene content.
5. `motionpaw.media.open_source("openmv:tcp:192.168.137.99:8081")`: `isOpened()` true, three consecutive `read()` calls returned `(True, ndarray(240, 320, 3, uint8))`, capture IDs advanced 10→12.
6. Hotspot power saving: Windows default "turn off when no devices connect" was disabled in Settings. Registry `HKLM:\SYSTEM\CurrentControlSet\Services\icssvc\Settings\PeerlessTimeoutEnabled` changed to 0. The hotspot stayed on while `ClientCount` was 0 and probes continued to succeed.
7. Standalone boot: after hashing/backing up the original board `main.py`, the new firmware was copied to `H:\main.py` and `H:\motionpaw_wifi_main.py`. After `machine.reset()` the board rejoined without a host-side script, answered pings, and the probe returned IDs 1–5 again (5 frames in 0.19 s ≈ 26.7 fps). This confirms unattended reboot into the Wi-Fi firmware. The actual post-reset frame is saved at `F:\systemengine\go\MotionPaw\reports\openmv_wifi_frame_20261222.jpg` (ignored by Git as a private capture).

## Host-side regression tests

```text
.venv\Scripts\python.exe -E -s -m pytest tests/test_openmv_wifi.py tests/test_openmv.py -q
28 passed in 2.56s
```

## Not yet validated / constraints

- Mechanical gimbal motion driven through the Wi-Fi protocol was not physically verified; returned pan/tilt are firmware targets. Live frames were returned with gimbal angles at the neutral (90°, 90°).
- The single laptop WLAN can keep a 5 GHz upstream association and broadcast the 2.4 GHz hotspot at the same time on this Realtek adapter. The dog has been verified at `http://192.168.137.202/` (ping, HTTP 200, `/js` `T=207`, MotionPaw `WavegoLink`, persisted across `T=600` reboot) while its own `192.168.4.1` AP remains available. With OpenMV powered on the same hotspot, the desktop displayed live analysis and the physical robot acknowledged the app's `T=111` STOP packets (fault-induced automatic stops, not a motion test). No deliberate robot motion or gimbal motion over Wi-Fi was validated.
- Stock WAVEGO AP uses a client limit of 1, so PC + OpenMV cannot both stay on it. The tested alternative is the laptop 2.4 GHz hotspot; phones that cannot create a 2.4 GHz hotspot are not required for this path.
- WINC `wlan.connect` can block inside the vendor driver when the link is missing/drops mid-attempt. A USB replug resets the board; stopping the script from the IDE does not reliably interrupt that C loop.
- Clearing the interpreter's cached `wifi_config` module is needed after editing its credentials while a raw REPL session stays alive. A normal reset or the deployed standalone boot starts with the new file.
- Only one TCP client at a time. The server waits for the previous client to finish/timeout before listening again, so an immediate reconnect after closing another client can time out. The link is unauthenticated and unencrypted; use only on an isolated local hotspot.

## Follow-up: transient late frame must not latch “image invalid”

After the dog and OpenMV were both on the hotspot, the desktop initially showed live frames and then stayed on `图像失效，请重新接入。` with its last picture frozen. A fresh probe against the same `192.168.137.99:8081` still worked, so the radio link was not down. The desktop journal showed why:

- The window had lost focus at 2.878 s and entered `STOPPED` for `blur`, but the camera continued delivering frames normally.
- At 387.953 s one frame was requested at 387.651 s, received at 387.852 s, and checked after a 301 ms delay — 1 ms over `control.fresh_ms = 300`. `Supervisor.observe` rejected it as `stale`, marked `camera = False` and latched `STOPPED`. `Runtime.tick` then raised its sticky `media_error`, closed the capture, and the UI kept telling the operator to reconnect. A second run confirmed the same failure could occur before any `select`, when the first inference warm-up caused a 301–302 ms stale check while in idle `PREVIEW`.
- **Fix in `motionpaw/supervisor.py`:** stale frames are always rejected and never enter pose/control, but a single stale frame in idle `PREVIEW` or `STOPPED` is now only dropped; no `camera = False` latch, no transition, no source close. `PREVIEW` with a selected target, `TRACKING`, `READY`, `MOVING` and `MANUAL` still stop on stale input. A source `source_timeout` during an active/selected state still stops motion and needs explicit manual reset, but no longer marks the camera hardware dead; fresh frames can resume the picture. The 300 ms threshold and the stop-first ordering were not loosened.
- **Regression tests in `tests/test_control.py`:** a late frame while `STOPPED` after `blur` keeps the camera healthy; a late frame in unselected idle `PREVIEW` is dropped without leaving `PREVIEW`; a late frame while `MOVING` still sends device zero at that tick; a `source_timeout` still stops but fresh frames are accepted again. `.venv\Scripts\python.exe -E -s -m pytest tests/test_control.py tests/test_acceptance.py -q` gave **64 passed**; the full suite gave **140 passed in 103.71 s**.
- **Final live check:** MotionPaw was restarted with both endpoints. The new run stayed in `PREVIEW`; during initial CPU warm-up one 301 ms‑class frame was rejected as `stale` in `PREVIEW`, then analysis continued and the UI showed the 320×240 `#152` picture with live pose/hand overlays and no `media_error`. The desktop also displayed `WAVEGO 台架`; an earlier run with both endpoints recorded a `T=111 STOP` hardware ACK from the real robot. This follow-up did not send any deliberate walking command.

## Follow-up: recover from a real socket timeout

- The check above covered only about 30 seconds. A longer run (19:31:53, journal `2e1528d41a6b4903a99cd8fa022c2450`) showed a second, different failure while the full test suite was running in parallel. Its last framed input was at 174.050 s (`seq=1078`, request 173.868 s, received 173.930 s); at 176.990 s the journal recorded `media_error OpenMV Wi-Fi 图像响应超时`, after which there were no more frames. An immediate probe still reached `.202:80` (105 ms) and `.99:8081` (18 ms), then returned three fresh 320×240 frames (`ids=1490–1492`, 94 ms each, 12.8 fps). The board did not hang and no USB reset was needed. This was a real `OpenMVNetworkCapture.read()` timeout (2.0 s socket deadline), not the earlier stale-frame path. CPU starvation while tests ran is a plausible contributor — the run's delivered-frame gaps grew to roughly 2 s — but the exact cause of the missed socket deadline is not proven.
- **Fix in `motionpaw/runtime.py`:** after a live `openmv:tcp:` source has connected, a socket read `OSError`/timeout now closes that socket and reopens the same source with 0.15→1.0 s retry backoff until the source is closed. The last reported pan/tilt target is restored on the new socket so its first `SNAP` does not jump to 90°/90°. The sequence counter continues; no `media_error` is latched for this transient. It does not weaken safety: while armed, `Supervisor` still hits its 300 ms `source_timeout` and commands STOP, and explicit reset is still required. Failed initial connection, malformed frames and non-network errors retain the existing failure path. The camera timeout itself was not raised.
- **Regression test:** `tests/test_openmv_wifi.py::test_wifi_source_reconnects_after_transient_read_timeout` injects a first-capture timeout, checks that a replacement capture returns the next frame, that the old capture is released, and that the replacement receives the saved gimbal pose. `tests/test_openmv_wifi.py` gave **21 passed**; control/acceptance gave **64 passed**; the full suite with the live app running gave **141 passed in 103.58 s**.
- **Live check after this fix:** MotionPaw was restarted at 19:40:26 against both endpoints (run `d41844f5d6644d9ab9d76f846f56a4cf`). Through 150.377 s it recorded 784 framed inputs (last `seq=1023`, 320×240, frame age 157 ms), no `media_error`, and no `control_error`; the desktop showed live analysis. The run transitioned `PREVIEW → STOPPED(blur)` at 43.280 s and the real robot returned three `hardware_ack` responses to STOP commands. Stale frames were rejected without latching, and frames continued after the 103.58 s full-suite run. A physical Wi-Fi stall was not injected deliberately; automatic recovery is covered by the scripted regression test rather than by forcing the access point off. No deliberate walking command was sent.
