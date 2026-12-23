# 实机测试：运动 ACK 超时不再要求一直人工复位

日期：2026-12-23。用户要求直接实机测试；无线 2.4 GHz 环境有明显抖动。

## 实测发现

- 旧版在约 3.87 s 发出的一次 FORWARD 的 HTTP 请求超时（`no_reply`），随后安全 STOP 已收到机器狗硬件 ACK，但状态仍停在 `STOPPED / robot_timeout`。继续举手势只记录 `hand_action`，不会运动。
- 这会把一次运输层抖动升级成人工复位，和“画面/网络超时后自动回预览”的目标不一致。但不能把超时当成无害：必须保留先 STOP、重试、禁止旧动作续跑。

## 调整

- `motionpaw/supervisor.py`：`RECOVERABLE_STOPS` 加入 `robot_timeout`。进入停止时仍立即作废授权、清空旧运动并发送 STOP；只有在 STOP 尝试结束、UI/焦点/云台/链路健康且恢复新鲜帧后，才回到**未武装**的 `PREVIEW / source_recovered`。
- `motionpaw/robot.py::WavegoLink.tick()`：链路离线时，除原先两次安全 STOP 重试外，每约 500 ms 继续 `_try_stop`；一旦再次收到机器狗 ACK，`online` 恢复，无需重启程序。新动作仍需新的手部识别和正常握手。
- `motionpaw/desktop.py`：提示改为画面或网络超时会立即停车、恢复后自动回预览；失焦等人为/非瞬时停止仍需人工复位。
- 验收：`lost_ack` 与 `stale` 一样保留原故障证据，但允许随后出现 `source_recovered`；不会恢复旧动作。

## 实机记录

运行 `runs/9de0f8a5b7ad4d3888fb06cb56daa864/events.jsonl`，程序 PID 32964：

- 186 秒内 195 次手部动作识别事件、284 条控制命令，包含 HOLD、前进、后退、左、右、STOP；存在大量机器狗返回的 `hardware_ack`，也记录到 88 条 `no_reply` 重试。
- `robot_timeout` 16 次，`source_timeout` 25 次，均按新路径从停止自动回到 `PREVIEW / source_recovered`（共 42 次恢复）；期间没有因 `blur` 或手动急停而锁死。38 次重新进入 `enabled → hand_immediate`。
- Wi‑Fi 仍会抖：画面读取延迟峰值约 1.4 s，取流自动重连 24 次；所以运动会有短暂停顿，而不是无抖动连续控制。
- 149.9 s 时最后一次目标丢失 `target_lost` 后停在 `STOPPED`，这次仍需要人工复位；该原因不是瞬时传输超时。
- 全量测试：`188 passed in 95.99s`。本记录只说明日志里的控制命令与 ACK；物理位移/方向仍以现场观察为准。
