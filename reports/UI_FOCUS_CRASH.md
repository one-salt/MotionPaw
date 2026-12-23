# 桌面窗口闪退与手势不前进

## 现象与根因

- 2026-12-22 19:30–19:53 的五次 `python.exe` 闪退均有同一签名：Windows 事件日志 `Application Error` 1000，异常 `0xc0000005`，故障模块 `.venv\Lib\site-packages\shiboken6\shiboken6.abi3.dll`，偏移 `0x30019`。崩溃时最近一次运行目录没有 `end` 事件，窗口不是正常退出。
- 用 `.venv\Scripts\python.exe -X faulthandler ... --desktop` 复现；stderr 记录 `Windows fatal exception: access violation`，当前线程的 Python 栈停在旧 `motionpaw/desktop.py:711` 的 `Window.event()`，即 `return super().event(e)`。其他线程分别阻塞在网络读取、MediaPipe、日志写入等位置，没有出现 Python 异常。
- 修复：删除 `Window.event()` 对 `QMainWindow.event()` 的 Python override。窗口激活/失焦继续由已安装的 `QApplication` 事件过滤器处理，并且只认 `obj is self` 的 `WindowActivate` / `WindowDeactivate`，保持原来的 `focus` / `blur` 语义不变。安全逻辑没有放宽：失焦仍发 `blur`，运行中仍会 STOP；恢复后仍须人工复位并重新授权。

## 验证

- `tests/test_m1.py::test_ui_space_focus_reconnect` 增加断言：`Window` 不再定义 `event` override；发送失焦/激活事件分别使 `can_reset` 变为 false/true。与 watchdog 测试一起 2 passed。
- 修复后以带 `-X faulthandler` 的真实桌面进程连接 OpenMV Wi-Fi 和 WAVEGO HTTP 启动；用系统窗口切换连续做了 10 轮 Notepad ↔ MotionPaw 的真实激活/失焦（另用隔离 Qt 探针确认 `QApplication.installEventFilter` 收到成对的 `WindowActivate` / `WindowDeactivate`），随后运行全量测试，进程仍存活且 Responding=True，stderr 中 `fatal exception` 计数为 0。截至 19:58:38 该 run 已连续采集约 4 分钟、OpenMV 帧仍在增长。
- 全量测试：`141 passed in 97.79s`。
- 没有在本轮实际发送机器狗前进命令；实机运动仍须用户在安全支撑条件下完成人工授权后验证。

## 为什么比手势没有前进

运行记录 `e50f25e1…` 里，手部已经稳定识别到 `Pointing_Up`（1 指）82 帧、`Victory` 47 帧，但 `state` 在启动 2.65 秒时因窗口获焦变化进入 `STOPPED/blur`，之后没有人工复位/授权，`hand_action` 和机器人 `command` 均为 0。旧运行也只有 STOP 或被拒绝的动作，没有已授权的 MOTION 命令。因此这是安全状态拦截，不是摄像头没识别到。

推荐手控步骤：

1. 双击更新后的 `wavego.cmd`（当前共享热点配置：OpenMV Wi-Fi + WAVEGO HTTP）。
2. 若右侧状态是 **已停止**，先点 **人工复位**，进入 **预览**。
3. 单手比出食指竖起的“1”，保持到该手面板显示 **已稳定**。注意 `Victory`（比耶）是 2 指=左，不是前进。
4. 点击 **启用手部控制**，进入已授权跟踪/READY；继续稳定保持手势最多约 1 秒会下发 FORWARD，松手/超时/切焦点/按空格或红色急停会 STOP。

> 2026-12-23 后续变更：手控默认自动授权，**启用手部控制** 按钮已删除。仍须等待稳定手势、自动进入 READY 后再持续保持手势；完整姿态控制可在 `config.toml` 设置 `hand_auto = false`。见 `reports/HAND_AUTO_DEFAULT.md`。
5. 急停或失焦后重复第 2–4 步；这是有意的两步安全授权，不会仅凭手势自动启动。

`wavego.cmd` 原先只传旧的 `--robot http:192.168.4.1`，没有 OpenMV Wi-Fi；在机器狗改为共享热点上的 STA `192.168.137.202` 后，这个入口会连到空地址并启动成 sim。现已改为：

```bat
call run.cmd --openmv-wifi 192.168.137.99:8081 --robot http:192.168.137.202 %*
```

原 WAVEGO 自身热点 + USB OpenMV 的回退方式仍可按 README 用 `run.cmd --openmv COM7 --robot http:192.168.4.1` 显式启动。
