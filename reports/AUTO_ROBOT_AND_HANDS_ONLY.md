# WAVEGO 自动重发现与纯手部默认模式

日期：2026-12-23

## 现场问题

- 19:53 左右开始的控制链路正常：OpenMV 画面、手部姿态和 WAVEGO 控制都有事件。
- 五分钟后复查发现程序仍存活、视觉与控制事件持续，但 WAVEGO 的 DHCP 地址变了。
  旧地址 `192.168.137.56` 一直 `robot_timeout / no_reply`；ARP 中同一 WAVEGO
  MAC（`8c:4f:00:95:05:a8`）已经出现在 `192.168.137.244`。
- `--robot auto` 原先只在启动时扫描一次。启动时没找到会直接退出；启动后 DHCP
  租约变化则仍向旧地址重试，所以要重启软件或手工改 IP。
- 同时，`config.toml` 里虽然是 `arm_gestures = false`，但 `hand_only = false`，
  因此仍会加载并绘制脸部、身体和姿态追踪；按需求应只识别手。

## 修复

### WAVEGO 后台自动发现

- 新增 `AutoWavegoLink`（`motionpaw/robot.py`），`--robot auto` 现在是一个持续
  生效的模式，而不是启动时一次性的解析结果。
- 启动立即进入桌面，后台线程用 `T=1001` 探测并校验 WAVEGO 的 JSON 回复。
  设备晚开机不会卡住界面。
- 已发现的地址先完成一次 `STOP` 往返，之后才标记在线；掉线后先重试旧地址的安全
  `STOP`，超过 1.5 秒仍不可达就在后台重新扫描。地址变化时切换端点并重新验证
  `STOP`，成功后由监督器自动回到未授权的 `PREVIEW`。
- 运行时快照新增 `robot_endpoint / robot_online / robot_discovering`；界面在
  离线时显示“WAVEGO 离线 / 正在查找”，不会让离线时的手势看起来已经下发。
- 显式地址 `--robot http:HOST` 和 `serial:COMx` 的行为不变。

### 默认纯手部

- `config.toml` 的 `[control] hand_only = true`。实时桌面只加载手部检测/21 点
  分类器，不启动姿态 Landmarker、脸/身体检测桥和追踪控制；顶栏/状态栏显示
  `Hands only`。
- 手势方向、立即启动、松开停车、超时停车与自动恢复逻辑保持不变。若以后要恢复
  身体追踪，可将 `hand_only` 改回 `false`。

### 摄像头断流后自动恢复

- 现场验证时发现：OpenMV 不在线产生 `camera_disconnect` 后，即使用户切到
  笔记本摄像头且手部已经识别，监督器仍永久停在 `STOPPED`。原因是
  `camera_disconnect` / `jpeg_truncated` 不在 `RECOVERABLE_STOPS` 中，而且
  `reconnect` 分支调用 `reset_tracking()` 时会清掉 `stop_reason`，连可恢复的
  停止原因也会丢失。
- 现在 `camera_disconnect` 与 `jpeg_truncated` 仍先立即停车并重发 STOP；新流
  必须有新的 `stream_id` 和实际到达的新鲜帧，等 STOP 重试结束且界面焦点、
  心跳、云台和机器人链路健康时，才自动回到未武装的 `PREVIEW`
  （`source_recovered`）。`reconnect` 保留原本的停止原因，避免状态机失忆。
- 自动恢复不恢复旧动作；仍须当前手部输入重新授权。模拟器 `demo` 的恢复时间
  从原先等待人工复位改为 4000 ms 自动 `PREVIEW`，相应测试期望已更新。

## 验证

- 全量自动测试：`191 passed`（新增两条摄像头断连/JPEG 抖动自动恢复测试）。
- 新增自动发现测试覆盖：启动时设备缺席不阻塞、后台发现后先 STOP 再上线、
  运行中掉线且 DHCP 改址后跟随到新地址。
- 更新后的实时程序以 `wavego.cmd` 等价参数启动（`--openmv-wifi
  192.168.137.99:8081 --robot auto`），进程正常存活；启动 15 秒内日志为
  `pose=0 / tracking=0 / hands=0`（设备当时离线，所以暂无手部输入），并持续产生
  `robot_discovery → robot_discovery_failed` 扫描事件，界面保持响应。
- 实机复测中，界面后来切到笔记本摄像头并有真人手部输入：共记录 111 次
  `hand_action`，说明手部识别有效；实际模型没有姿态检测/追踪事件，界面也没有
  脸部或身体骨架。OpenMV 初始不在线导致 `camera_disconnect` 后，旧进程仍保持
  `STOPPED` 且 `commands=0`；这正是补充自动恢复逻辑的原因。测试期间 WAVEGO
  和 OpenMV Wi-Fi 地址仍有超时，未完成机器人实际运动的新版本复测。
- 本机在最终验证时 `192.168.137.99` 和 WAVEGO 均 ping 超时，因此真实手部重新
  上线、掉线改址后的机器人复测留待两台设备通电后进行；单元测试只证明发现与
  切换逻辑，不等同于实机运动验证。
