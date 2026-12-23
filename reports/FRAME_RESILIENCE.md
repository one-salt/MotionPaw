# 帧延迟与重连：预览不中断，控制只吃新鲜帧

> 后续修订（2026-12-23 19:39）：`robot_timeout` 现在也先停车、重试并确认 STOP，链路和新鲜画面恢复后自动回到未武装 PREVIEW；暂时离线时仍每约 500 ms 重发 STOP。下文关于 robot_timeout 必须人工复位的描述是当时版本；最新见 [ROBOT_TIMEOUT_LIVE_RECOVERY.md](ROBOT_TIMEOUT_LIVE_RECOVERY.md)。

## 问题

用户反馈“总是画面超时要人工复位”，希望取消这种保护。安全上不能取消
**武装状态下的超时停车**：失去新鲜视觉输入时继续运动比停车更危险。因此这次改的是
保护机制的工作方式，而不是把保护关掉：

- 之前的慢帧先进入控制队列，再因为超过 `fresh_ms = 300` 被 Supervisor 拒收，
  同时触发 `source_timeout`/`inference_timeout` 和 STOPPED；预览也因此卡住或断开。
- 读帧超时或 socket 断开后，取流线程退出，UI 只能等用户重启/重新接入。
- 画面年龄、控制年龄、Wi‑Fi 延迟和推理延迟混在一起，用户只看到“画面超时，请人工复位”。

## 现在的行为

1. **控制只接收新鲜帧。** 取流线程在收到画面后立即检查读帧耗时；推理线程排队前和推理完成后
   再检查。只要读帧、排队或推理阶段已让帧超过 `fresh_ms = 300`，该帧只进入显示通道，
   不写控制队列、不驱动手部动作。正常新鲜帧仍走原控制/授权路径，所有停车规则保留。
2. **预览独立更新。** 慢帧可以继续刷新画面，但界面标为“仅预览”，隐藏姿态/手部叠加，
   并且手部按键和自动识别都不消费它。下一次新鲜帧到达才恢复完整叠加。
3. **画面新鲜度独立。** `preview_fresh_ms = 1500` 只用于判断显示是否过期；控制阈值仍是
   300 ms。`stream_notice` 分开提示“读帧慢”“重连中”“推理慢/排队慢”“等待新画面”
   “只有过期画面”与真正离线，不再把所有延迟都当成需要人工复位的故障。
4. **TCP 自动重连。** 已连上的 `OpenMVNetworkCapture` 默认超时从 2.0 s 调到 1.6 s；
   取流线程遇 `OSError`/超时会自行释放旧 socket，以 0.15 s 起步、上限 0.6 s 退避重连，
   保留最近云台目标。除了硬超时，连续两次读到耗时 ≥ 800 ms 的慢帧也会主动换 socket，
   不等到 1.6 s 的硬截止；单次慢帧只进入预览，随后恢复快帧就清零计数。重连期间若已处于
   受控运动状态，Supervisor 的 300 ms 新鲜度停车线仍然生效。状态通过 `reconnecting`、
   `reconnect_attempts`、`reconnects`、`reconnect_error` 暴露；初次连接失败或协议/格式错误
   仍按原错误显示，不无限静默重连。
5. **观察字段。** UI 的 `state` 继续只含纯控制行，新增 `display`（宽度/高度/序号等纯显示元数据）、
   `age`/`preview_age_ms`/`control_age_ms`、`preview_only`/`preview_reason`、`stream_notice`、
   分阶段耗时 `read_ms`/`queue_ms`/`infer_ms`/`frame_ms` 及最大值、慢帧/丢弃计数。
   重连与预览事件不会写进姿态授权输入；旧控制帧也不会覆盖更新的预览图。每秒或在预览/重连
   状态变化时写一条 `pipeline` 到 `events.jsonl`（含控制/预览年龄、耗时、丢弃与重连状态），
   并单独记录 `link_reconnect_failed`、`link_reconnected`，让日志能区分链路慢还是推理慢。
6. **手控权威不误触发人体跟随。** 手部动作获得授权后，上半身锚点的大跳变不再否决手指指令
   （`TRACKING` 中同帧启动手控也包含在内），但会清除该人的锁定、令独立目标跟踪器复位并
   hold 云台，跳变帧不会拿来更新跟随目标或下发云台设定值，只会写一条 `tracking_reset`；
   真正的手臂/身体授权运动遇到同类跳变仍按原规则 STOP。

## 边界

- 正在 `MOVING` 时若 300 ms 内没有再收到新鲜控制帧，Supervisor 仍会立即进入 STOP 流程；
  可恢复停止在 STOP 重试完成且 UI、焦点、云台、链路和新帧恢复后回到未武装的 `PREVIEW`，
  不会自动恢复旧动作。
- 手控主动 STOP、急停/空格、追踪开始后的失焦、机器人链路超时、帧序/数据损坏等仍是
  不可自动解锁的停止，需要人工复位。
- 这次没有放宽 `fresh_ms = 300`。慢帧被安全隔离，所以不会因为“迟到的旧画面”触发控制，
  但真正的输入断流仍会停车；UI 会保留最新预览并说明正在重连/等待。
- 重连基于已连接源；进程启动时没有可连接端点的情形保持原报错，不会假装已经在线。

## 代码位置

- 控制与在线监督：`motionpaw/runtime.py`（`Source.capture`、`Source.process`、`Desktop.tick`
  的显示/控制分路、主动慢读重连、诊断字段与 `pipeline` 日志）、`motionpaw/openmv.py`
  （1.6 s 帧截止时间）。
- 状态机与旧预览：`motionpaw/supervisor.py`（只消费新鲜帧；手动操作者跳变不会把即时手控
  重新钉死在人工复位；`MOVING` 手控和下一位操作者的手控接管有豁免，其它故障仍锁停）、
  `motionpaw/desktop.py`（仅预览绘制、延迟提示）。
- 配置与校验：`config.toml`、`motionpaw/core.py`（`preview_fresh_ms` 必须大于 `fresh_ms`
  且不超过 5000 ms）。

## 验证

- 隔离回归先跑 `.venv\Scripts\python.exe -m pytest -q tests/test_control.py tests/test_openmv_wifi.py tests/test_m1.py -x`：
  **103 passed**。
- 独立测试员新增 `tests/test_resilience_recovery.py`：**16 passed**，覆盖手控/身体控制的 STOP
  分流、读帧慢与推理慢进入仅预览后恢复、Wi‑Fi 重连记账与云台复位、仅预览帧不能授权、
  配置校验及 1.6 s 默认截止。发现并修复一个生产回归：清除 `last` 后同一次观察里
  `previous.frame` 的空引用。
- 新增 `tests/test_resilience_followup.py`：**4 passed**，覆盖连续两次慢读主动换 socket、
  硬超时仍能恢复、跳变帧不会驱动跟随云台、以及 TRACKING 中手控接管不被身体跳变否决。
- 全量 `.venv\Scripts\python.exe -m pytest -q`：**185 passed in 98.33 s**。
- **实机复核没有在本轮完成**：19:14 检查发现笔记本热点已无客户端，OpenMV `.99` 与
  WAVEGO `.119` 均不在线；重启热点后仍只有 `192.168.137.1`，没有设备重新入网。
  因此本报告只把自动化测试算作已验证；真实链路恢复、重连次数与实机延迟仍需设备上电后复核。
