# 手部控制按钮白蓝闪烁与点击丢失

## 现象与根因

- 用户反馈点击 **启用手部控制** 前按钮反复变白、蓝色与白色之间闪烁，总是来不及点到。20:13 检查运行 `275ed787…` 时应用与 OpenMV 视频正常、没有崩溃。
- 旧 `desktop.py` 用 `s["age"] >= 0 and s["age"] < cfg["fresh_ms"]`（300 ms）决定按钮是否 enabled。`s["age"]` 是当前 UI tick 到 **最近一帧 source.request_ms** 的毫秒数，约 5 FPS 的流在帧间自然从几十毫秒涨到 300+ ms；样式规定 disabled 时背景 `#f5f8fb`（白），enabled/primary 为 `#66ccff`（蓝）。
- 对实测运行逐 tick 重建：约 54–107 次启/禁用翻转每分钟，共 851 次；帧间隔均值 218 ms、最长 16081 ms。这是显示/启用门槛随帧间年龄抖动，不是识别失败。
- 即使点到，`Supervisor.tick` 原先只在 `elif pose:`（有新的已接受帧）分支处理 `hand_enable`，落在无帧 tick 的点击会被直接消费而没有效果。STOPPED 的 `reset` 也有同样空窗。

## 修复

- `Supervisor` 保留最长 1 秒（`hand_hold_ms`）的显式 `hand_enable` / `reset` 请求；在后续获得新鲜 pose 时再按原判定执行。请求本身不授权运动；手势必须在 `MOVE`、状态/焦点/时延/机器人链路等原检查全部通过才会 arm。超时、失焦或其他 fault 清空请求。复位同样要等 `healthy`。
- `desktop.manual_controls_available(s, state)` 仅要求 live、ready、已收到帧、无 error、状态为 PREVIEW；UI 不再用 300 ms 的帧级安全门槛做样式。真正调度控制命令时仍按原 300 ms `fresh_ms` 拒绝真正过期的观测。`reset` 的启用在 live 会话中保持可用。
- `runtime.py` 手部标签只是显示状态：在无 error 的帧间保留最近一次显示，Supervisor 仍单独要求新鲜帧才处理运动。避免手部面板/提示在正常帧间闪烁。
- 新增回归：点击落在 camera frame 之间的 tick 可以授权，无后续新帧超过 1 秒则请求过期，聚焦后的复位点击在下一帧仍可完成；以及按钮可用性不受亚帧 age 抖动影响。

## 验证

- 目标回归：`tests/test_control.py` 50 passed；`tests/test_hands.py` 16 passed。
- 全量：`145 passed in 97.90s`（2026-12-22）。
- 重启新进程 PIDs 38852→21024→28516，run `32813d5fa6604c0a94efc46e1c3017d5`。运行前 171 秒 732 帧、无 transition（仅启动 self_check PREVIEW）、无 reject/media_error；实时截图在帧年龄 14197 ms 时仍看到 **启用手部控制** 为蓝色可点。按同一真实日志重建旧规则会翻转 167 次，新规则仅首帧到达时禁用→启用 1 次，此后保持。
- 本轮没有在实机上实际点按钮并观察运动：属于安全授权操作，需用户在镜头前保持稳定手势后完成。测试只验证到达窗口的点击不会在帧间丢失和授权条件不放宽，不代替实机运动验证。
- 170 秒左右相机和机器狗均失去 ping、热点客户端数回到 0；曾确认 OpenMV 直连取流正常且应用能重连，随后两块 Wi-Fi 设备都无响应。Windows 热点重启成功但 12 秒后仍无客户端。若设备只是休眠/断电，重新上电即可；未验证这一轮的 Wi-Fi 掉线根因。

## 后续变更（2026-12-23）

- 用户反馈修复后仍要抢着点 **启用手部控制**，要求删除按钮并默认启用手控。上述按钮可用性修复已成为历史；本轮已删除该按钮以及不再使用的 `manual_controls_available`，改为单手 1–4 指稳定后自动授权。详见 `reports/HAND_AUTO_DEFAULT.md`。
