# OpenMV 2.4 GHz 笔记本热点图传

OpenMV H7 + WINC1500 通过 2.4 GHz Wi-Fi 把 QVGA 画面和 P4/P5 云台请求送到电脑。2026-12-22 已在这台 Windows 笔记本 + OpenMV Cam H7 上实测跑通。


> **2026-12-23 更新（地址自动发现）**：Windows 移动热点的 DHCP 租约可能变化——机器狗在 12-22 是 `192.168.137.202`，12-23 实测已经是 `192.168.137.49`。现在 `wavego.cmd` 和下列命令使用 `--robot auto`，由 MotionPaw 并发探测热点 IP 并校验 WAVEGO 的 `T=1001` JSON 应答。不要再把 `.202` 当成永久地址。手机无法开 2.4 GHz 热点时可让电脑自己开共享热点；OpenMV 的 `.99` 是静态地址，机器狗是 DHCP。

旧的 `motionpaw_follow_main.py` USB 图传仍保留在仓库和备份中；Wi-Fi 图传运行 `motionpaw_wifi_main.py`，两者不能同时运行。

## 为什么不用机器狗自带热点

WAVEGO 官方固件的热点把 `maxClients` 固定为 1，电脑和 OpenMV 不能同时接入。实测电脑单独连 `WAVEGO` 时能打开 `http://192.168.4.1/`（HTTP 200），OpenMV 单独也能扫描到它，但 WINC1500 的 `wlan.connect` 在等待关联/DHCP 时容易死等，Ctrl-C 无法打断。改用笔记本共享的 2.4 GHz 热点，OpenMV 用静态 IP 接入。2026-12-22 晚些时候又通过 USB 把机器狗设为 **AP+STA**，让它作为客户端加入同一热点（`192.168.137.202`），同时保留自己的 `WAVEGO` 热点；配网和验证见 [WAVEGO 配网记录](../reports/WAVEGO_WIFI.md)。之后两块板同时在线，桌面用 `--openmv-wifi 192.168.137.99:8081 --robot http:192.168.137.202` 联合运行，实时图像/骨架与机器狗对 STOP 的硬件回报同时出现；没有故意发送行走指令。2026-12-23 发现 DHCP 地址会变化，当前启动入口改用 `--robot auto`，见文首节。

- 热点：Windows 设置 → 网络和 Internet → 移动热点，共享可上网的网卡，通过 WLAN 共享，频段 2.4 GHz，WPA2 Personal。最初实测共享“以太网”；后来实测同一块 Realtek WLAN 连接 5 GHz 上游（`Tsinghua-Secure`）时，也能同时由 Wi-Fi Direct 虚拟网卡承载 2.4 GHz 热点。
- 热点 SSID、密码以你本机 Windows“移动热点”设置为准；密码不要提交到代码仓库。笔记本热点网卡地址通常为 `192.168.137.1`。
- 在移动热点页面关闭“节能：未连接任何设备时自动关闭”。用静态 IP 时 Windows 的 `ClientCount` 可能一直显示 0，系统会把它当作无设备，默认约 5 分钟后关热点；关闭节能后已确认保持在线。
- 实际承载热点的是隐藏的 Microsoft Wi-Fi Direct Virtual Adapter（`本地连接* 2`，`192.168.137.1`）。`netsh wlan show interfaces` 显示的是物理网卡状态：共享以太网且物理 WLAN 空闲时会显示 disconnected；共享 5 GHz Wi-Fi 上游时物理 WLAN 保持连接，2.4 GHz 热点也可以同时在线（配网时实测 WinRT `ClientCount=1`）。

Windows 重启后移动热点通常需要重新手动打开一次，SSID/密码/频段会记住。现在同一笔记本热点既承载 OpenMV 图传，也承载机器狗 STA 的 HTTP：两路同时在线已验证。机器狗配网后 `192.168.137.202` 可直接访问，配置写入 `boot` 并在 ESP32 软复位后仍自动重连。不要再用旧的 `http:192.168.4.1` 走热点路径；可继续用机器狗自带 `WAVEGO` AP 作为直连备用。

## 板端配置

板子本地 `H:\wifi_config.py`（已加入 `.gitignore`，不要提交到仓库）：

```python
SSID = "MotionPaw-Link"
KEY = "PUT_HOTSPOT_PASSWORD_HERE"
PORT = 8081
STATIC_IP = "192.168.137.99"
NETMASK = "255.255.255.0"
GATEWAY = "192.168.137.1"
DNS = "192.168.137.1"
```

要点：

- `STATIC_IP` 可选；不写则沿用 DHCP。Windows 移动热点实测 DHCP 下 `wlan.connect` 卡住，而先 `wlan.ifconfig((STATIC_IP, NETMASK, GATEWAY, DNS))` 再连接会立即返回成功。静态地址应在热点子网内且没被别的主机占用。
- 改 `wifi_config.py` 后如果是在已运行的 MicroPython 解释器里重跑，需要复位或重新加载模块，否则 `import wifi_config` 还是旧配置。
- 部署：把 `motionpaw_wifi_main.py` 拷到板子的 `H:\main.py` 和 `H:\motionpaw_wifi_main.py`。原来的 USB 启动脚本已保存在仓库 `hardware_backup/openmv_main_before_wifi.py`（与部署前的 `H:\main.py` SHA-256 相同）。要恢复 USB 启动，把该备份拷回 `H:\main.py` 并复位即可。
- 也可以不改 `main.py`，在 OpenMV IDE 打开 `motionpaw_wifi_main.py` 后点击运行。USB 线只供电时板子会从 `main.py` 启动并自动连热点。

复位后的串口输出应依次包含：

```text
MOTIONPAW_WIFI_BOOT
MOTIONPAW_WIFI_STATIC ('192.168.137.99', '255.255.255.0', '192.168.137.1', '192.168.137.1')
MOTIONPAW_WIFI_CONNECT 1
MOTIONPAW_WIFI_READY 192.168.137.99 8081
MOTIONPAW_WIFI_WAITING 192.168.137.99 8081
```

如果停在 `MOTIONPAW_WIFI_CONNECT 1` 很久，是 WINC1500 在 C 驱动里等待连接事件；此时 Ctrl-C/IDE 停止都不一定生效，需要重新拔插 OpenMV USB 让新配置从文件加载。若访问点已经关闭，`wlan.connect` 会较快返回失败并重试。

## 电脑端使用

1. 确认 Windows 移动热点开着，2.4 GHz、节能关闭。`ping 192.168.137.99` 应能通，约 2–4 ms。
2. 同时使用 Wi-Fi 图传和已配网的机器狗 HTTP：

```bat
run.cmd --openmv-wifi 192.168.137.99:8081 --robot auto
```

`--robot auto` 会扫描 `192.168.137.0/24` 并只接受带 WAVEGO `T=1001` JSON 应答的主机，因此机器狗 DHCP 地址从 `.202` 变成别的地址时不用改命令。也可直接双击 `wavego.cmd`。

或者在已打开的 MotionPaw 桌面窗口点 **切换源 / 设置**，在 **OpenMV Wi-Fi 取流** 中填主机 `192.168.137.99`、端口 `8081`，点击该按钮。`openmv:tcp:192.168.137.99:8081` 是内部源名，桌面会转换成这个地址。桌面/启动参数中的机器狗地址建议写 `--robot auto`；若要固定地址则写 `http:HOST`，但 Windows 移动热点的 DHCP 租约可能变化（2026-12-22 是 `.202`，次日为 `.49`）。如果桌面已经用错地址启动，请退出后用上面的组合命令重新启动。直接通过 USB 串口控制机器狗时，`--robot serial:COM8` 也可用（波特率由程序处理），但不要和另一客户端同时占用串口。

3. 命令行独立验流：

```bat
.venv\Scripts\python.exe -E -s -m tools.openmv_wifi_probe 192.168.137.99:8081 --frames 5 --save reports\wifi_frame.jpg
```

4. 在自己的 Python 代码里取帧：

```python
from motionpaw import media

capture = media.open_source("openmv:tcp:192.168.137.99:8081")
try:
    ok, frame = capture.read()   # ok=True, frame: (240, 320, 3) uint8 BGR
    print(frame.shape, capture.last_capture_id)
finally:
    capture.release()
```

`read()` 返回 `(ok, frame)`，不是单独的 ndarray。需要换地址时改 `open_source` 字符串即可。

## 协议与边界

电脑连接 OpenMV 的 `<IP>:8081`。每次请求固定 6 字节：`b"SNAP"` + 水平绝对角 + 俯仰绝对角。每个请求返回一帧新采集画面，格式与 USB 云台固件一致：18 字节大端帧头 `>4sIHHIBB` 加图像负载。

| 帧标记 | 负载 | 帧头字段 |
| --- | --- | --- |
| MP17 | RGB565 | 标记、采集序号、宽、高、字节数、水平角、俯仰角 |
| MP18 | JPEG quality 45 | 同上 |

- 首选 JPEG（MP18），板端压缩失败时自动回退 RGB565（MP17）。
- 板端对两轴做 30°–150° 限幅和每 40 ms 最多 4° 的限速；回报的是固件设定角，不代表机械已经到位。
- 主机校验帧头、尺寸、长度上限和采集序号递增；`OpenMVNetworkCapture.read()` 在 1.6 秒内没收到完整一帧会抛 `OpenMV Wi-Fi 图像响应超时`。桌面运行时，已连上的 TCP 源遇到这种超时或 socket 断开，会释放旧 socket、按 0.15–0.6 秒退避重连同址，并保留最后一次云台目标。慢帧（读帧或推理超过 300 ms）只进入显示槽，标为“仅预览”并隐藏姿态/手部叠加，不送入控制；预览新鲜阈值是独立的 1500 ms，超时会给出延迟提示而不会直接把相机标成掉线。武装状态下若 300 ms 内没有新鲜控制帧，仍触发 STOP；STOP 重试结束且 UI、焦点、云台和链路均健康，再有新鲜画面时，会从瞬时故障自动回到未武装的 **PREVIEW**，不会自行恢复动作；要重新做手势才能启动。红色急停、追踪开始后的失焦、机器人超时或其他故障仍需要人工复位。初次连接失败或帧格式错误仍走原有报错路径。详见 [帧延迟与重连说明](../reports/FRAME_RESILIENCE.md)。
- 板子一次只服务一个 TCP 客户端。客户端断开后要等当前请求/5 秒接收超时结束，服务端才会重新监听；刚关掉一个取流端立刻重连可能暂时超时。
- TCP 明文、无认证，仅供隔离的本地热点使用，不要映射到公网。

## 实测记录（2026-12-22）

- 板卡：OpenMV Cam H7（OpenMV4 with STM32H743），OpenMV v4.8.1，MicroPython v1.26.0-77，WINC1500 固件 19.7.6.19.6.1.1377184。
- 启动后 `MOTIONPAW_WIFI_STATIC` 打印静态四元组，`MOTIONPAW_WIFI_READY 192.168.137.99 8081` 后进入等待；笔记本 ping 3/3 成功（2–4 ms）。
- `tools.openmv_wifi_probe 192.168.137.99:8081 --frames 5 --save ...` 返回 5 帧 320×240 JPEG，约 29.1 fps，并保存了可正常查看的实拍图。
- `motionpaw.media.open_source("openmv:tcp:192.168.137.99:8081")` 实际调用：`isOpened() == True`，连续 3 次 `read()` 均返回 `(True, (240, 320, 3) uint8)`，采集序号 10→12。
- 关闭热点节能后，心跳/探针继续成功。软复位并从部署的 `H:\main.py` 独立启动后再次探针成功（序号从 1 重新开始），5 帧约 26.7 fps。
- 主机侧最终回归：`tests/test_openmv_wifi.py` 21 passed（含瞬时超时后自动重连的脚本化回归）；`tests/test_control.py` + `tests/test_acceptance.py` 64 passed；全量 141 passed in 103.58 s。全量测试期间桌面仍在实时收流，运行到 150.377 s 记录 784 个带帧输入、无 `media_error`/`control_error`。同日另一次联合实机运行中，机器狗对 STOP 命令返回三次 `hardware_ack`；没有发送行走动作。
- 尚未实测：通过 Wi-Fi 驱动云台机械运动；以及在没有脚本化模拟的情况下主动断开热点来验证现场自动重连（自动重连目前由单元测试覆盖）。机器狗侧已单独验证：WinRT `ClientCount=1`、同一热点内 `ping 192.168.137.202`、`GET /` 返回 200、`/js` 查询 `T=207`、`motionpaw.robot.WavegoLink(..., "http:192.168.137.202")._send({"T":207})` 以及 `T=600` 软复位后的自动重连。
