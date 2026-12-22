# OpenMV USB camera input

The Motion Paw host runs both the MediaPipe Pose Landmarker Lite and Gesture Recognizer models on each received frame. OpenMV captures a fresh QVGA frame only after the host sends `SNAP`; the response is `MPAW` + big-endian capture id, width, height, JPEG length + JPEG bytes. The 262144-byte cap and increasing capture id are checked by the host.

## Safety and installation

The original board program tracked yellow blobs and generated P4/P5 servo PWM. It was backed up before replacement. The supplied `motionpaw_stream_main.py` is camera-only and does not import servo/PWM APIs, but installing it replaces the board's autorun program. Desktop hand preview uses this same camera-only program.

1. The original board file is backed up at `hardware_backup/openmv_main_original_20261218.py` and the camera-only file has already been copied to `H:\main.py`.
2. The current session was started from the OpenMV REPL with `exec(open('main.py').read())`. The stream program does not issue PWM commands on P4/P5.
3. Run `openmv.cmd` or choose the USB source in the desktop window. Enter the current COM port.
4. A soft reset returned this board to the REPL rather than automatically running `main.py`. On a later session, if no stream starts after reset, use OpenMV IDE to run `main.py` or reconnect and issue the REPL command above. Cold-boot auto-start has not been verified.
5. To restore, stop Motion Paw, copy the backup file back to `H:\main.py`, then reset the board. The backup file is `hardware_backup/openmv_main_original_20261218.py`.

## Host tests

The USB packet parser, JPEG integrity, sequence progression and source selection are covered by `tests/test_openmv.py`. Those tests use a fake serial device and do not access hardware. Successful software tests are not evidence of real camera, frame-rate, end-to-end latency, or gimbal operation.

## 2026-12-18 状态更正

后续云台试验临时将板端改为纯 P4/P5 固件，测试后已将相机流文件恢复为 `H:\\main.py`，文件 SHA-256 为 `D50342C170D084EED5705201702D3B5D0CBF105E718319D4518C734E7BAC8A46`。串口复连后没有成功启动或确认图传，本次桌面端取帧超时。请在 OpenMV IDE 中运行 `main.py` 后再启动 `openmv.cmd`。相机程序文件已恢复，但实时帧当前尚未复核。

## RGB565 raw fallback (2026-12-18)

The board currently streams 320x240 RGB565 raw frames with `MP16` packets because its JPEG compression fails. Desktop `OpenMVCapture` decodes both the legacy `MPAW` JPEG protocol and `MP16` RGB565. The host-side regression covers both formats. Realtime capture was observed at approximately 6.1–6.4 fps, so JPEG compression performance remains unresolved. See `reports/M2_CAMERA_RAW.md`.

## Combined camera and gimbal protocol (2026-12-18)

`motionpaw_follow_main.py` adds the MP17 frame header with the firmware's current P4/P5 servo setpoints. The first `SNAP` request probes support. After MP17 is confirmed, the host sends two absolute servo-angle bytes with each frame request. The firmware clamps both axes to 86–94 degrees. MP16 devices continue receiving four-byte `SNAP` requests and never receive a gimbal command.

The new source was copied to the OpenMV flash drive as `H:\main.py` after backing up the prior file. Source and device SHA-256 are `D1E1F3C24C690D00AEAC880A733EC398C25E97C86E95A719ED41087FFAB7BADF`. After closing Motion Paw and releasing COM7, the REPL became available and the new MP17 program was started directly. It returned QVGA frames and firmware positions for `(90,90) → (91,90) → (90,91) → (90,90)`. This is device-reported setpoint validation, not measured mechanical angle validation. Keep the hardware ±4-degree limit until physical direction and framing are measured.
