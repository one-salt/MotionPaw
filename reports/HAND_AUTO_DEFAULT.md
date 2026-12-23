# 手部控制默认自动授权

> 历史记录。后续用户要求去掉胳膊/上半身识别并取消稳定等待，当前默认已改为纯手部、第一帧立即响应；见 `IMMEDIATE_HAND_ONLY.md`。本文保留当时的自动授权与手动复位设计背景。

日期：2026-12-23

## 触发原因

用户反馈上一版尽管修掉了按钮随帧龄变白/变蓝的闪烁，仍必须抢着点击 **启用手部控制** 才能开始手势控制，要求删除按钮并默认启用手控。上一版按钮可用性修复的背景见 `UI_MANUAL_CONTROL_FLICKER.md`。

## 改动

- `config.toml` 的 `[control]` 新增 `hand_auto = true`。`core.settings` 要求该项必须是布尔值。
- `Supervisor.tick` 新增自动授权请求：当 `hand_auto` 为真、仍在 `PREVIEW`、机器狗链路在线且无重试、画面里恰好有一只手处于稳定 1–4 指状态时，把 `hand_request` 设为当前时刻。这个请求与脚本显式发送 `hand_enable` 进入同一条路径；`hand_enable` 事件继续保留，供自动化/脚本使用。
- 自动请求不是运动授权本身。仍须在同一轮有有效的手势 pose、fresh frame、机器人 ARM 应答；进入 `READY` 后仍须连续确认手势（`confirm_ms` / `min_samples`）才会产生运动命令。超时、失焦、人工急停、链路错误仍按原逻辑进入 `STOPPED`，且仍必须点击 **人工复位**；复位后若手仍稳定，会再次自动请求手控，不需要再点一个“启用手部控制”按钮。
- `desktop.py` 删除 **启用手部控制** 按钮、其初始禁用逻辑和不再使用的 `manual_controls_available`；更新 PREVIEW/STOPPED 提示文字。
- 完整姿态控制仍保留：在 `config.toml` 设 `hand_auto = false` 并重启后，选择操作者并点击 **启用手势**。默认自动手控下，手部姿态可直接进入 `READY`。
- README 与两份旧 UI 报告已加上此后续变更说明，避免把“按钮样式”当成当前操作方式。

## 验证

- `tests/test_control.py`：55 passed。
- 新增/调整的回归覆盖：默认情况下稳定单手 1–4 指无需按钮即自动启动；不稳定手指不启动；`hand_auto = false` 时仅手指不会启动、显式 `hand_enable` 仍有效；`hand_auto` 非布尔值被配置校验拒绝；失焦 STOP 后人工复位且手仍稳定会再次自动请求；旧有显式点击请求跨调度 tick/无新帧过期测试仍在关闭自动时通过。
- 全量测试：`149 passed in 97.60s`（2026-12-23）。
- 未做本轮实机镜头前手势验证：测试时电脑热点已开启、WLAN 正常，但 OpenMV（192.168.137.99）与 WAVEGO（192.168.137.202）均无 ping 应答，未强行动作命令。实机运动需在设备上电并进入相机实时后，由用户保持稳定手指亲眼确认。

## 网络与云台边界（用户同轮提问）

- Windows 移动热点可把电脑当前联网（Wi-Fi 或以太网）共享出去，不需要手机再为电脑供网；只要电脑自己仍连着可上网的 WLAN，热点与 WLAN 可同时工作。完全失去 WLAN 上行时热点可能自动关闭，这是 Windows 的行为。
- 云台没有放开物理/固件范围：OpenMV 固件和 `Source.set_gimbal` 都保持舵机 30°–150°（中心 90°，即 ±60°）；实际相机跟随的 `track_gimbal` 已使用 `pan_limit = tilt_limit = 60`。`config.toml` 的 `pan_limit = 45` / `tilt_limit = 30` 是姿态监督状态机 `Supervisor.gimbal` 的保守软件限位；再调大不会让实体舵机越过 30°–150°。

## 后续更新（2026-12-23 晚些时候）：为什么仍然“不动”

上述记录的“未实机验证”后来复现：`runs/bca5eeb5884e415e9e1966bc29905a41` 在 2.5 秒时收到失焦事件，控制器虽然仍在无授权、无运动的 PREVIEW，也被锁进 STOPPED，整场没有任何 command；而且 `wavego.cmd` 仍硬编码旧 DHCP 地址 `.202`，机器狗当天实际在 `.49`，三次 STOP 都超时。现已更正为：

- 仅在已经选择操作者或已授权/运行（TRACKING/READY/MOVING/MANUAL）时，失焦才锁 STOP；无授权的 PREVIEW 失焦只暂停自动手控，重新聚焦即可继续，不需要“人工复位”。未能聚焦时不会 ARM。
- 机器狗改为 `--robot auto`，启动时并发探测热点并通过 `T=1001` JSON 应答确认当前地址（当天实测发现 `.49`）。旧的固定地址仍可用 `--robot http:HOST` 显式指定。
- `Supervisor` 输出新增 `focused`；STOPPED 的提示不再被姿态识别错误覆盖；PREVIEW 未聚焦时会提示点击窗口。

本节的验证与限制见 `reports/HAND_STARTUP_AND_DHCP_FIX.md`；上面的“验证”一节是当时历史记录。
