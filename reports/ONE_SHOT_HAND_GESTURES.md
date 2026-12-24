# 手部一次性手势：握手、跳跃、拇指向下停止

在原有“1–4 指立即驱动四足”的纯手部模式上，新增三种不经过 `MOVING` 状态的单手命令：

| 手部姿态 | 动作 | WAVEGO 请求 | 生效方式 |
|---|---|---|---|
| `Closed_Fist` 握拳 | `HANDSHAKE` 握手 | `{"T":112,"func":2}` | 首次识别即异步执行一次 |
| `Thumb_Up` 拇指向上 | `JUMP` 跳跃 | `{"T":112,"func":3}` | 首次识别即异步执行一次 |
| `Thumb_Down` 拇指向下 | 立即停止 | 安全 `STOP` 流程 | 最高优先级，锁存 `STOPPED / thumb_down` |

## 为什么一次性动作必须异步

WAVEGO 原厂的 `/js` 请求处理是同步的：握手和跳跃在动作结束前会占住这一条 HTTP 控制连接（本项目的请求超时为 10 秒）。如果仍在 GUI/控制循环线程里调用，画面和急停都会一起卡住。因此 `WavegoLink.start_special()` 只提交一个后台线程，由 `tick()` 在后续帧收取成功或超时：

- 同一时刻只允许一个一次性任务，重复手势不会被排队。
- 请求期间 `WavegoLink.special_pending` 为真，监督器暂停普通手部自动驱动与再次触发。
- 成功后才发出 `command`（`one_shot=True, valid_until_ms=None`）和 `response`（`response_type="hardware_ack"`，`ack.applied` 是 `HANDSHAKE` 或 `JUMP`）。
- 失败或 10 秒超时不会发出伪成功命令：记录 `response_type="no_reply"`，置链路离线并返回 `robot_timeout`；既有安全 STOP 重试与瞬时故障自动恢复仍有效。
- 一次性动作本身不改变 `link.action == "STOP"`，不产生 `MOVING`、`device_start` 或四足连续步态；动作由 WAVEGO 原厂固件完成。握拳或拇指向上被持续保持时只触发一次；该手势完全消失满 `confirm_ms`（400 ms）后，再次完整识别才会触发下一次。

## 门控与安全

- `Closed_Fist` / `Thumb_Up` 只在 `PREVIEW` 或 `TRACKING`、有新鲜控制帧、窗口有焦点、链路在线、没有 STOP 重试也没有待处理的一次性请求时接受。界面会显示“执行中”。
- `Thumb_Down` 在 `observe()` 中先于所有普通手部逻辑处理；即使在 `READY`、`MOVING`、`PREVIEW` 或已停止状态，也会要求安全停车并锁存 `STOPPED / thumb_down`。这是必须人工复位的有意停止，不是可自动恢复的网络超时。
- 一次性动作期间仍可操作红色急停；新的手指姿势不会绕过待处理手势直接发运动命令。
- `hand_only = true` 未改变：只加载手部关键点，不加载人脸/人体姿态模型。
- 新常量与逻辑位于 `motionpaw/robot.py`（`SPECIAL_ACTIONS`, `SPECIAL_TIMEOUT`, `start_special`, `tick`）、`motionpaw/supervisor.py`（`special_hand_action`）、`motionpaw/runtime.py` 与 `motionpaw/desktop.py`。

## 验证

- 新增 `tests/test_special_gestures.py`：覆盖握手/跳跃的异步请求参数与 10 秒超时、单飞互斥、超时转 `robot_timeout`、自动发现链路的故障传播、两种手势首帧只发一次及松开后重触发、拇指向下打断持续运动、空闲时锁存，以及离线/失焦门控。
- 全量测试：`.venv\Scripts\python.exe -m pytest -q` → **199 passed in 25.41s**。
- 截至编写本记录，电脑当前未连接 MotionPaw 热点，WAVEGO 和 OpenMV 的 `.99/.119/.49/.56/.244` 均不在线，因此 **未完成真机握手/跳跃验证**；不能用模拟器结果声称四足已实体执行。真机验证时需架空空载、先确认 `T=112` 返回应答，并保留随时断电的独立措施。
