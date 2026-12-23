# 纯手部、立即响应的手势控制

> 后续更新（见 `TRACKING_DECOUPLED.md`）：用户随后要求恢复人体/相机追踪。当前默认改为 `hand_only = false`、`arm_gestures = false`；手部仍是识别到 `finger_ready` 即触发，但默认同时加载人体、头脸和相机跟随。本文保留纯手部模式（`hand_only = true`）的设计与验证记录。

日期：2026-12-23

## 用户要求与结论

用户要求“把胳膊的识别去掉，手部识别到就马上行动，不要等稳定了”。目前的默认配置是 `hand_only = true`、`hand_auto = true`：

- 实时视频源不再加载姿态/上半身或人脸模型，也不构造人体、人脸或追踪候选；只运行手部检测与 21 关键点分类。模拟源和显式设置 `hand_only = false` 的可选完整人体路径仍然保留，供旧测试和脚本使用。
- 界面在纯手部模式下不再显示“选择操作者”“启用相机跟随”“启用手势”“启用手部控制”这些与人体追踪有关的控件。手势面板直接显示识别到的手指数量和处理结果。
- 单手几何识别出 1–4 指（`finger_ready`）后，第一帧就会产生 `hand_action`、自动请求手部模式；不再等 `finger_stable` 的 400 ms 稳定窗口，也不需要点按钮或等待界面显示“已稳定”。
- 同一轮若能立即完成机器狗 `ARM` 应答，就立刻进入 `MOVING`（原因 `hand_immediate`）；不再等待 `ready_ms` / `confirm_ms`。在真实 WAVEGO 链路上，运动中的手指数量变化会在下一帧立刻换向并发送完整的 `T=111` 方向命令。
- 1 秒 `motion_ms` 单次运动上限、`hand_hold_ms` 的短时保持、断链/超时/失焦保护、停止后的**人工复位**要求均保留。机器狗离线时无法完成 ARM 握手，状态会因 `robot_timeout` 变为**已停止**；软件只能继续识别手，不能隔空驱动离线机器狗。

## 实现位置

- `config.toml`：`[control]` 默认 `hand_only = true`；`hand_auto = true`，`motion_ms = 1000`，`hand_hold_ms = 1000`。
- `motionpaw/core.py`：校验新增的 `hand_only` 必须为布尔值。
- `motionpaw/runtime.py`：读取 `hand_only`；实时源分配帧时只创建 `HandModel()`，跳过 `Landmarker`、`DetectionBridge` 及人体/人脸推理，不再向监督器送人体候选。`Source.swift` 只保留延迟判断，手势门禁交给监督器。
- `motionpaw/supervisor.py`：新增 `ready_fingers()`，默认读取 `finger_ready`（兼容旧测试的 `finger_stable`）；允许在人体姿态报错时使用手部几何产生动作候选；`hand_auto` 只要求这一帧有一个可行动的 1–4 指手。`hand_mode` 与 `ready_fingers` 对应后进入 `READY`，首个 READY 帧直接 `MOVING / hand_immediate`；通过 `WavegoLink.can_retarget_action` 能力位即时换向。
- `motionpaw/robot.py`：`WavegoLink` 标识可以原子替换方向；严格的 `SimLink` 保持原确认模型。
- `motionpaw/desktop.py`：纯手部模式下隐藏人体追踪相关控件并改写面板提示，显示“已识别 N 指，立即执行”；状态从日志实际状态读取。
- `tests/test_control.py`、`tests/test_hands.py`、`tests/test_tracking.py`、`tests/test_m1.py`：覆盖 4 个方向的第一帧即时授权、不稳定/未确认几何不启动、`hand_only` 配置校验、纯手部不创建 `Landmarker`、新重放时间；旧完整人体路径测试显式关闭 `hand_only`。

## 验证与限制

- 2026-12-23：`pytest -q` 全量 **159 passed**（98.19 s）；`compileall` 通过；`git diff --check` 无空白/冲突标记错误。
- 重启到新代码后的首个实时进程 run `497b40ee85dc430b85f387bccea1ce23` 已确认：界面标题为“手势即时控制”，副标题 **Hands only**，没有“选择操作者/启用相机跟随/启用手势/启用手部控制”控件；OpenMV Wi-Fi 实时帧（320×240）和手部结果正常更新，没有 `media_error`。
- 实际手势观察：`ms=101708` 的 `hand_action` 记录为 `gesture=2_fingers, action=LEFT, state=PREVIEW`，同一时间戳已经自动发出 ARM 请求；没有 `candidate`/稳定期事件。随后 HTTP 请求因 `urlopen error timed out` 失败，Supervisor 在同一个 `ms=101708` 从 PREVIEW 转入 STOPPED（`reason=robot_timeout`）。这说明纯手部识别→立即请求机器人的软件链路已经实测；之后即使继续识别手指（例如 3 指 RIGHT、4 指 BACKWARD），日志也只记录 `hand_action`，状态保持 STOPPED，直到点击**人工复位**并重新授权。
- 机器狗 `192.168.137.49` 当时没有 ping 应答，所以本轮无法验证真实机械运动。之前同一座舱在机器狗在线时已经收到过 `1_fingers` 动作日志、HTTP `ARM` / `UPDATE` 及 STOP 应答；新的“第一帧立即动作”仍建议在架空四足或急停在手边时，由用户举 1 指实测，再依次试 2–4 指及换向。
