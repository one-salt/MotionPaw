# 恢复人体追踪，但让手部单独负责动作

日期：2026-12-23

## 本次调整

用户先要求“把胳膊的识别去掉，手部识别到就马上行动”，随后又发现追踪程序没有了。问题在于第一版把 `hand_only = true` 设成了默认值；这个开关同时关闭了人体模型、头脸/骨架显示、操作者选择和相机跟随，不只是去掉了胳膊动作。最终方案把两条功能解耦：

- **看得见、追得上的部分恢复**：默认 `hand_only = false`，实时源重新加载 `Landmarker`、`DetectionBridge`、手部检测和分类，桌面重新提供操作者选择、骨架/目标显示与相机跟随。
- **胳膊不再驱动机器人**：新增 `[control] arm_gestures = false`。监督器仍接收人体关键点用于追踪，但把姿态类别按 `NEUTRAL` 处理，不接收原来的双臂平举/左/右/停止等动作语义。急停按钮/空格、失焦、断链、超时保护仍由独立的控制状态机执行。
- **手部立即行动不变**：`hand_auto = true`、`hand_hold_ms = 1000`；`finger_ready` 的第一帧即可 `hand_action` 并自动请求、完成授权，不等待 `finger_stable` 的 400 ms。自动授权除空闲 `PREVIEW` 外，在已经选中操作者、处于 `TRACKING/相机跟随` 的状态也可开始；手部模式和方向变化仍走原有监督器，而不是模型直接驱动电机。

## 实现位置

- `config.toml`：`hand_only = false`、`arm_gestures = false`、`hand_auto = true`。
- `motionpaw/core.py`：`settings()` 检查 `arm_gestures` 必须是布尔值。
- `motionpaw/supervisor.py`：`Supervisor(..., arm_gestures=True)` 记住人体动作开关；`observe()` 在应用手部几何动作前把 `pose.gesture` 规范为 `NEUTRAL`（`arm_gestures=False` 时）；`auto_hand` 允许 `PREVIEW` 与 `TRACKING`；原先的姿势错误/人体目标丢失仍作为追踪故障处理。
- `motionpaw/runtime.py`：`Desktop` 创建实际监督器时传入 `config["control"]["arm_gestures"]`。
- `motionpaw/simulation.py`：测试用 `Simulation(arm_gestures=...)` 可显式关闭；默认 `True` 保留原有手动姿势控制与旧安全回归用例。
- `motionpaw/desktop.py`：有追踪模式时重新显示选择操作者/启用/跟随按钮；`immediate_hand = hand_only or not arm_gestures` 只控制“立即手部”的提示与隐藏稳定进度条，不再因为手部无法等待而隐藏追踪控件。
- `README.md`：主流程改为“默认运行人体追踪，但手臂姿势不授权动作；手部仍首帧执行”。`reports/IMMEDIATE_HAND_ONLY.md` 顶部标注为被当前模式替代的历史记录。

## 验证与边界

- `tests/test_control.py` 新增 `arm_gestures` 类型校验，验证关闭胳膊动作时模拟的平举动作不会触发 `device_start`，并验证 `TRACKING` 中第二根手指出现的第一帧即从 `READY` 进入 `MOVING / hand_immediate`，此前没有鼠标 `enable`。
- `tests/test_hands.py` 的纯手部模式测试显式设置 `hand_only = True`；`tests/test_m1.py` 的手势按钮回归测试显式设置 `arm_gestures = True`，避免旧的手动工作流用例受新默认值影响。
- 控制专项 `tests/test_control.py`：66 passed；`test_control.py + test_hands.py + test_tracking.py`：89 passed。最终全量测试（含新的追踪中手部自动动作用例）：**162 passed in 98.15s**；`git diff --check` 通过，相关模块 `py_compile` 通过。
- 实际重启 `wavego.cmd`：新版本以 `--robot auto` 自动发现机器狗；抓到的运行 `9362716fd81d430eaea8d23fa2a18f2f` 在 6108 ms 收到 OpenMV 连接超时，但向当前在线的 WAVEGO 成功发送 `STOP` 并收到 `hardware_ack`，说明机器狗 `.119` 链路正常。
- **现场受限**：17:55 之后 OpenMV `.99` 对 ping、TCP、专用取帧探针均不可达，串口只有 WAVEGO 的 COM8，因此本轮无法在真实画面上确认恢复后的骨架/跟随；需要 OpenMV 重新上电并在线后，重启 MotionPaw 再看实时人体追踪。代码级与模拟测试中，追踪模型恢复且不授权手部以外的动作。

## 使用提醒

1. 确认 OpenMV 在 `MotionPaw-Link` 热点中，默认地址 `192.168.137.99:8081`。
2. 重新启动 `wavego.cmd`（只保留一个窗口）；它会自动寻找机器狗的新 DHCP 地址，不需要再写死 `.49`。
3. 人进入画面可选操作者进行追踪/相机跟随；手臂不作为机器人动作开关。举起单手 1–4 指立即对应前进/左转/右转/后退；红色急停/空格、失焦或断链后需要人工复位。
