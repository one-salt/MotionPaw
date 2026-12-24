# Motion Paw

Motion Paw is a Windows desktop prototype for camera-based person tracking and gesture control of a WAVEGO Pro robot dog. Pose and hand recognition run locally on the computer. OpenMV supplies the camera stream and controls the two-axis gimbal. Robot motion remains disabled unless a WAVEGO endpoint is explicitly selected.

## Current capabilities

- Preview a built-in demo, local video, computer camera, or OpenMV USB / Wi-Fi camera.
- Detect 21 hand landmarks with local MediaPipe models in the default hands-only mode; optional upper-body pose remains available when `hand_only = false`.
- Optionally click **启用追手** to aim the OpenMV gimbal at a hand using only the smoothed 21-point hand landmarks. No shoulder, neck, facial, or body-pose data participates in hand-only following.
- Use one raised finger for forward, two for left turn, three for right turn, and four for backward. The first fresh recognised hand frame acts immediately; a switch to another direction is debounced, and the older upward-index forward gesture remains supported.
- Send WAVEGO high-level HTTP or USB/UART commands when explicitly started in robot mode.
- Log state transitions and commands locally, with simulation, replay, and automated tests.

The WAVEGO adapter and gesture mapping pass automated tests. Real WAVEGO movement, direction, stopping time, and loss-of-connection behavior still require a four-feet-off-ground bench test. An HTTP response confirms that the interface replied. It does not confirm that the robot physically completed an action.

## Windows setup

Requirements are 64-bit Windows and Python 3.11. The project includes the pose and gesture model files, so inference does not download models at runtime.

1. Clone or download this repository.
2. Run `setup.cmd` once to create `.venv` and install the pinned dependencies.
3. Run `desktop.cmd` for the simulation, or `video.cmd` for the bundled demo recording.

The first dependency installation needs internet access. Subsequent local inference works offline.

## Run modes

| Command | Use |
| --- | --- |
| `desktop.cmd` | Start the desktop UI with simulated keypoints and virtual robot output |
| `video.cmd` | Replay the bundled demo video through the local vision models |
| `run.cmd --camera 0` | Open computer camera 0 |
| `run.cmd --openmv COM7` | Read the OpenMV USB camera on COM7 |
| `run.cmd --openmv-wifi 192.168.4.5:8081` | Read the OpenMV Wi-Fi camera (use the IP printed by the board) |
| `run.cmd --mode replay --input samples\benchmark.avi` | Reprocess a local video |
| `run.cmd --mode sim --fault wifi` | Run a simulated Wi-Fi failure case |

Each run writes configuration and event logs under `runs/`. That directory is ignored by Git.

## WAVEGO Pro bench mode

With the laptop hosting the 2.4 GHz hotspot described below, double-click `wavego.cmd` (or run it from a terminal). It starts MotionPaw immediately and discovers the robot dog's current DHCP address in the background on the shared hotspot, so a late power-on or a changed lease does not block the UI:

```bat
wavego.cmd
:: run.cmd --openmv-wifi 192.168.137.99:8081 --robot auto
```

For the original single-client WAVEGO hotspot and an OpenMV connected over USB, connect the computer to `WAVEGO`, verify `http://192.168.4.1/` opens, and call `run.cmd` directly:

```bat
run.cmd --openmv COM7 --robot http:192.168.4.1
```

The default control path is **hands only**: **immediate finger gestures for motion**, with no pose model or face/body recognition loaded. With `[control] hand_auto = true`, `arm_gestures = false`, and `hand_only = true`, the PC loads only the hand detector/21-keypoint classifier; operator selection and the pose skeleton are hidden. The **启用追手** button is available in this mode and is opt-in: when enabled, the gimbal follows only the smoothed hand landmarks (a lone hand is acquired on the first visible frame; with multiple hands click a box to choose one). It never reads pose, shoulder, neck, or body evidence. Set `hand_only = false` only if you want to re-enable the pose model and its person-tracking UI. Arm poses (`STOP`, `FORWARD`, `LEFT`, `RIGHT`, `BACKWARD`, `NEUTRAL`) are deliberately discarded by the Supervisor; only the red STOP button/Space, focus loss, timeouts or a hand action can drive the control state. Show exactly **one** hand with one to four extended fingers: one finger maps to forward, two to left, three to right, and four to backward. The first fresh frame with a recognised finger pattern (`finger_ready`) is issued as `finger_command` and `hand_action` immediately; the Supervisor automatically requests hand mode and arms on that same frame without waiting for **已稳定** or a mouse click, whether or not hand-follow is enabled. Once the robot ARM acknowledgement arrives, the next confirmed hand-command frame enters **MOVING** with reason `hand_immediate`. The one-second motion limit still applies. Hand landmarks pass through a lightweight per-track One-Euro filter (21 points × xyz; min cutoff 1.2 Hz, speed-adaptive beta 0.04 px/s), and finger extension uses hysteresis (entry 132°/1.06×, hold 120°/1.01×) while raw geometry is still evaluated on every frame. To avoid rapid direction flicker, only the *first* count bypasses confirmation: a different count must either win two of the last three frames or persist for at least 80 ms (two consecutive samples), otherwise `finger_command` is withheld; the running direction is kept by the existing one-second hand hold until the switch is confirmed. On a real `WavegoLink`, that confirmed change replaces the direction by sending a complete `T=111` command; simulated links follow the strict acknowledgement path. See [hand stability notes](reports/HAND_STABILITY.md) and [hand-only gimbal follow](reports/HAND_ONLY_FOLLOW.md). A recognised direction is held for `hand_hold_ms` (one second) across brief detection gaps, then the app stops when that hold expires or another input fault is detected.

Three hand gestures are also available as **one-shot** commands: **Closed_Fist → 握手 (`HANDSHAKE`, `T=112 func=2`)**, **Thumb_Up → 跳跃 (`JUMP`, `T=112 func=3`)**, and **Thumb_Down → 立即停止**. They fire on the first recognised gesture frame without waiting for stability or a click. HANDSHAKE and JUMP are accepted only in `PREVIEW` or `TRACKING` with a fresh frame, focus, a reachable robot and no command already pending; they never create `MOVING` or a `device_start`. Thumb_Down has priority in every state and latches `STOPPED / thumb_down`; the other two require releasing the gesture for 400 ms before showing it again. The WAVEGO stock firmware blocks its `/js` handler while performing each one-shot motion, so this request is sent on a daemon thread with a 10-second timeout while normal finger commands wait. An HTTP timeout raises `robot_timeout`, marks the link offline, sends STOP with retries, and can return to unarmed `PREVIEW` after the normal recovery path; it never resumes the one-shot. See [one-shot hand gesture notes](reports/ONE_SHOT_HAND_GESTURES.md).

`wavego.cmd` passes `--robot auto`. The desktop starts immediately and `AutoWavegoLink` scans the laptop hotspot in a background thread, validating WAVEGO's `T=1001` JSON reply. If the robot is absent at startup or its DHCP lease changes later, the UI stays responsive and automatically rescans after a short grace period; a discovered address is only used after a STOP round-trip succeeds. The robot must be online for the ARM handshake and actual movement. See [auto robot discovery and hands-only notes](reports/AUTO_ROBOT_AND_HANDS_ONLY.md). A red STOP, focus loss after tracking starts, or another non-recoverable fault latches **已停止**; click **人工复位** before showing a finger again. Transient source, inference, UI-heartbeat, camera-disconnect/JPEG, and robot-link faults still stop and repeat STOP first, but when the STOP retries have finished and UI/focus/gimbal/link are healthy with a fresh frame from the new stream, the state returns to unarmed **PREVIEW** (`source_recovered`) automatically. It never resumes the previous motion by itself: a newly recognised finger gesture is needed. A late or slow frame is never fed to the controller: while a real movement is active, loss of fresh control input still reaches the existing STOP path after 300 ms. In parallel, the desktop keeps showing the newest delayed frame as **仅预览** (`preview_fresh_ms = 1500`, overlays and control inputs suppressed), retries a dropped TCP stream in the background with 0.15–0.6 s backoff, including two consecutive slow reads of at least 800 ms before the 1.6 s hard deadline; it also resets the independent framing tracker on a hand-authorised anchor jump and logs a periodic `pipeline` summary plus reconnect events, so link delay, inference delay, reconnection and a true offline source remain distinguishable. See [frame resilience notes](reports/FRAME_RESILIENCE.md). In an idle, unselected **PREVIEW**, focus loss only pauses the automatic request. `hand_only = true` is the default; setting it to `false` restores the pose model and tracking controls. To re-enable arm/upper-body gesture-to-motion mapping, set `arm_gestures = true` and add `hand_auto = false` for the old manual workflow. The documented commands are `{"T":111,"FB":1,"LR":0}`, `{"T":111,"FB":0,"LR":-1}`, `{"T":111,"FB":0,"LR":1}`, and `{"T":111,"FB":-1,"LR":0}`. Stop is `{"T":111,"FB":0,"LR":0}`. Live capture is throttled to 12 FPS to limit recognition contention. Programmatic `hand_enable` events are still accepted for scripted control. See `reports/TRACKING_DECOUPLED.md` for the current decoupled tracking/finger control, `reports/TRANSIENT_AUTO_RECOVERY.md` for automatic recovery after a camera timeout, `reports/ROBOT_TIMEOUT_LIVE_RECOVERY.md` for the later robot-link recovery and live test, and `reports/IMMEDIATE_HAND_ONLY.md` for the preceding finger-only implementation; `reports/HAND_AUTO_DEFAULT.md` and `reports/UI_MANUAL_CONTROL_FLICKER.md` are historical records of the earlier button-based workflow.

For USB/UART, use an explicitly identified serial port, for example:

```bat
run.cmd --openmv COM7 --robot serial:COM20
```

Keep the robot supported with all four feet off the ground for initial motion tests. Verify the physical stop behavior and keep an independent way to remove power. The stock WAVEGO firmware's behavior after Wi-Fi loss has not been validated by this project.

## OpenMV Wi-Fi camera

The OpenMV H7 + WINC1500 sends JPEG frames to the PC through a **2.4 GHz hotspot hosted by the laptop** (`MotionPaw-Link`, gateway `192.168.137.1`). The stock WAVEGO access point allows only one client, so the laptop-hosted hotspot is the shared network instead. OpenMV has static address `192.168.137.99:8081`; the robot dog has also been switched to AP+STA and joins the same hotspot as a DHCP client (`.202` on 2026-12-22, `.49` a day later), while keeping its own AP at `192.168.4.1` for direct fallback; `wavego.cmd` rediscovers the current lease at launch. The robot join persisted across an ESP32 reset and answered MotionPaw's HTTP battery query. With both boards on the hotspot, the desktop simultaneously displayed live OpenMV video and reached the physical robot link (hardware STOP acknowledgements); deliberate robot motion was not exercised in that session. See [WAVEGO join record](reports/WAVEGO_WIFI.md). USB streaming is unchanged; do not run the USB and Wi-Fi firmware scripts at the same time.

1. In Windows **Settings → Network & internet → Mobile hotspot**, select an Internet-connected upstream, share over WLAN, set the network band to 2.4 GHz, choose a WPA2 name/password, and switch off power saving ("turn off mobile hotspot when no devices connect") so the link stays up. The first hardware check shared Ethernet; the tested Realtek adapter also shared an active 5 GHz Wi-Fi connection while broadcasting the 2.4 GHz hotspot. Pause Windows Update on metered/tethered links where appropriate.
2. Copy [wifi_config.example.py](openmv/wifi_config.example.py) to the OpenMV filesystem as `wifi_config.py` and fill in the local hotspot name, password and static address. This device-only file is excluded from Git. The verified configuration uses `STATIC_IP = "192.168.137.99"`, `NETMASK = "255.255.255.0"`, `GATEWAY = "192.168.137.1"`, `DNS = "192.168.137.1"`. A fixed address avoids a WINC1500 `wlan.connect` hang while waiting for DHCP. Pick an unused address in the hotspot's subnet if `192.168.137.0/24` is already in use.
3. Deploy [motionpaw_wifi_main.py](openmv/motionpaw_wifi_main.py) to the board (the tested board boots it as `main.py`; the original USB boot script is backed up in `hardware_backup/openmv_main_before_wifi.py`). The serial log prints `MOTIONPAW_WIFI_STATIC (...)`, `MOTIONPAW_WIFI_READY 192.168.137.99 8081`, then `MOTIONPAW_WIFI_WAITING 192.168.137.99 8081`. If it prints only `MOTIONPAW_WIFI_CONNECT 1` and stays there, the WINC driver is blocked inside `connect`; replug the camera USB rather than waiting.
4. On the PC, open the desktop camera:

```bat
run.cmd --openmv-wifi 192.168.137.99:8081
```

Or click **切换源 / 设置 → OpenMV Wi-Fi 取流** and enter host `192.168.137.99` and port `8081`. From Python the same live stream is `from motionpaw import media; capture = media.open_source("openmv:tcp:192.168.137.99:8081")`; `capture.read()` returns `(ok, frame)` with `frame` shaped `(240, 320, 3)` and `capture.release()` closes the socket. To check the transport alone, run `.venv\Scripts\python.exe -E -s -m tools.openmv_wifi_probe 192.168.137.99:8081 --frames 5 --save reports\wifi_frame.jpg`.

Every request returns one fresh frame and carries the absolute pan/tilt angles. On 2026-12-22 the hardware bench check returned five 320×240 JPEG frames at about 29 fps, the desktop capture API returned valid `(240, 320, 3)` uint8 frames, and the same stream came back after a soft reset confirmed standalone boot. The TCP link is unauthenticated and unencrypted, so use it only on an isolated hotspot. The robot dog can now join the same hotspot as `192.168.137.202`; its HTTP battery query, MotionPaw client and reset persistence were verified. With both boards powered together and passed to the desktop as `--openmv-wifi 192.168.137.99:8081 --robot auto`, live camera analysis and physical robot STOP acknowledgements were observed in the same session. On 2026-12-23 the lease changed several times; `--robot auto` now rediscovers in the background instead of keeping a startup-only address. A slow frame during preview is shown without pose/hand overlays and is never sent to the controller; only a fresh, fully processed frame may produce control input. The 300 ms control freshness limit, explicit finger STOP, out-of-order rejection and armed-state STOP on missing fresh input remain intact. A live TCP source retries a transient timeout or disconnect in the background with backoff while preserving the last gimbal setpoint. A transient `source_timeout`, proactive `stale`, or `inference_timeout` leaves the system in unarmed PREVIEW after healthy fresh frames return; explicit stops, focus loss after tracking starts, and other non-recoverable faults still need manual reset. Frame age for display, recovery thresholds, preview-only reasons and reconnect counters are separate from the control-input clock and exposed in the UI/log; see [frame resilience notes](reports/FRAME_RESILIENCE.md). The full validation history, including this follow-up, is in the [OpenMV validation record](reports/OPENMV_WIFI.md). See also [WAVEGO join record](reports/WAVEGO_WIFI.md) and [Wi-Fi 操作说明](openmv/WAVEGO_WIFI.md).

## Tests and reports

Run the automated suite with:

```bat
test.cmd
```

The repository contains simulation, control-state, tracking, OpenMV protocol, and WAVEGO adapter tests. Reports under `reports/` distinguish simulation results from hardware observations. Generated screenshots, run logs, caches, local environments, and package archives are excluded through `.gitignore`.

See [M3 bench progress](reports/M3_ROBOT_BENCH.md), [M2 tracking results](reports/M2_TRACKING.md), and [model details](models/README.md) for implementation notes and current validation limits.
