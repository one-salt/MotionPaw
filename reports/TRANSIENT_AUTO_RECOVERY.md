# 瞬时画面异常：立即停车，恢复后自动回预览

> 后续修订（2026-12-23 19:39）：实机测试中一次运动 HTTP ACK 丢失会触发 `robot_timeout`，原行为会一直锁到人工复位。现已把 `robot_timeout` 纳入可恢复集，并在机器人暂时不可达时每约 500 ms 继续安全重发 STOP。正文中“robot_timeout 不能自动恢复”的段落是当时的规则；最新行为与实测见 [ROBOT_TIMEOUT_LIVE_RECOVERY.md](ROBOT_TIMEOUT_LIVE_RECOVERY.md)。

> 后续增强（2026-12-23 晚）：慢帧现在只作为“仅预览”显示，不再进入控制队列；控制与预览使用独立的 300 ms / 1500 ms 新鲜度阈值，TCP 源可后台自动重连。当前实现与验证见 [帧延迟与重连](FRAME_RESILIENCE.md)。本报告保留的是上一版“先触发再解锁”的历史行为与当次实机记录。

## 问题与证据

用户反馈“总是画面超时要人工复位”。复核 2026-12-23 18:32 的运行
`runs/89dfaa37b0774ab59d6b49957d3f0405/events.jsonl`：

- 进入 `MOVING` 后，姿态/手部推理偶尔出现约 0.65 秒的空窗；`control.fresh_ms = 300`
  的源超时在 10.668 s、93.571 s、103.603 s、133.850 s 等处触发
  `STOPPED / source_timeout`。
- 停车本身正确，但旧状态机只有点击“人工复位”才离开 `STOPPED`。该运行共有 20 次
  状态迁移、279 次 `hand_action` 和 39 条命令，却因为反复锁定而长时间停在“已停止”。
- 同时存在的 `robot_timeout`、失焦、人工急停等不属于瞬时画面异常，不能一起自动恢复。

## 规则

`motionpaw/supervisor.py` 新增 `RECOVERABLE_STOPS = {"source_timeout", "stale", "inference_timeout"}`。
这三类原因仍然**先发 STOP、推翻授权代次、清空旧队列并锁定状态**，阈值没有放宽。
其中 `stale` 只指正在控制时的迟到帧；未选择操作者的空闲预览仍只丢帧、不触发停车。

在 `STOPPED` 中，只有以下条件全部满足才自动回到**未武装的 PREVIEW**：

- UI 心跳、窗口焦点、相机流、云台接口、机器人链路均健康；
- STOP 的两次重发已执行完（机器人端也收到了停止）；
- 当前 epoch 之后已有新鲜画面，并且帧龄小于 `fresh_ms`。

恢复事件记为 `source_recovered`。它不握手 ARM、不恢复上次动作，也不绕过新画面的手势授权。
红色急停/空格、追踪开始后的失焦、`robot_timeout`、`operator_jump`、`frame_order`、
`jpeg_truncated` 等非可恢复停止仍需要“人工复位”。已经 `STOPPED` 后又收到这些优先停止时，
仍会覆盖原来的可恢复原因，防止擅自解锁。

`motionpaw/desktop.py` 同步更新状态提示：瞬时画面超时显示已立即停车、画面恢复后自动回预览；
其他停止仍提示人工复位。自动手控提示不再笼统地说所有停止都要复位。

## 验证

- 新增控制测试：
  - `test_source_timeout_auto_recovers_to_preview_without_rearming`：超时瞬间仍发零命令，后续新鲜帧
    自动回 `PREVIEW/source_recovered`，不自动重新进入 `MOVING`；
  - `test_hand_gesture_restarts_after_auto_recovery_without_reset`：无需点击，重新举手势后再次
    进入 `READY` 和 `MOVING/hand_immediate`；
  - `test_explicit_stop_during_recovery_wait_keeps_manual_reset`：等待恢复期间显式停止仍锁住。
- `tools/acceptance.py` 的 `stale` 回放验收保留原故障证据，同时确认随后出现
  `source_recovered`；其余故障的“必须停止并锁住”断言不变。
- `.venv\Scripts\python.exe -m pytest -q tests/test_control.py`：**69 passed**。
- `.venv\Scripts\python.exe -m pytest -q`：**165 passed in 97.55 s**。

## 实机与桌面验证

用 `wavego.cmd` 在 18:47:05 重启（运行 `8ade0bb217d84b08aa783df61784bf56`，进程
29312 → 35428，OpenMV `.99:8081` 与自动发现的 WAVEGO `.119` 均在线）。新运行中实际观察到：

- 52.231 s：`MOVING → STOPPED / source_timeout`；随后 52.431 s：
  `STOPPED → PREVIEW / source_recovered`，期间没有人工复位；
- 57.760 s：`TRACKING → STOPPED / source_timeout`；随后 57.961 s：
  `STOPPED → PREVIEW / source_recovered`。STOP 命令收到 WAVEGO `hardware_ack`；
- 回到 `PREVIEW` 后没有自动恢复旧动作；直到 60.461 s 才由新的手势识别进入
  `READY`/`MOVING`。桌面事件栏同步显示“画面超时”后紧跟“画面恢复”；
- 随后 60.639 s 出现的 `operator_jump` 仍然锁在 `STOPPED`，直到 69.372 s 人工复位
  才回到预览，证明非瞬时故障的人工复位保护仍然有效。

本报告记录的是软件与真实 USB/热点链路联调结果；未在台架上测量四足步态或自动停车距离。
