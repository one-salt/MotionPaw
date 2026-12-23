# WAVEGO Pro 接入笔记本热点记录

日期：2026-12-22（Asia/Shanghai）

## 结果

WAVEGO Pro 通过 USB 串口配置为 **AP+STA**：保留自己的 `WAVEGO` 热点
（`192.168.4.1`），同时作为客户端接入笔记本的 2.4 GHz 热点
`MotionPaw-Link`。机器狗获得 `192.168.137.202`，从笔记本可以 ping 通并访问
HTTP 控制接口。配置写入机器狗的 `boot` mission，ESP32 软件复位后自动重连。

## 链路

- 笔记本物理 WLAN 连 `Tsinghua-Secure`（5 GHz），Windows Mobile Hotspot
  通过 Wi-Fi Direct 虚拟网卡同时广播 2.4 GHz `MotionPaw-Link`，热点网段
  `192.168.137.0/24`。WinRT 状态为 `OperationalState=On, ClientCount=1`。
- OpenMV 原先分配的静态地址是 `192.168.137.99:8081`；本次配置机器狗时
  OpenMV 没有接在电脑上（COM7/H: 不存在），因此本轮只重新验证了机器狗。
- 机器狗串口：`COM8`，Silicon Labs CP210x，VID:PID `10C4:EA60`，115200。

## 实际配置

给机器狗串口发送一行 JSON（末尾 `\n`）：

```json
{"T":400,"mode":1,"ap_ssid":"WAVEGO","ap_password":"<WAVEGO 热点密码>","channel":1,"sta_ssid":"MotionPaw-Link","sta_password":"<你的笔记本热点密码>"}
```

这是 WAVEGO 官方 `Config.h` 中 `CMD_SET_WIFI_MODE` 的参数格式，固件位于
`wavego_pro_platformio/WAVEGO_Pro_PlatformIO/src/main.cpp` 的
`CMD_SET_WIFI_MODE` 分支与同目录 `Wireless.cpp` 的 `setWifiMode()`。
`mode=1` 会调用 `WiFi.mode(WIFI_AP_STA)`、`WiFi.softAP(...)` 和
`WiFi.begin(...)`，等待最多约 10 秒；成功后把该步骤写回 `boot`。

本次串口收到的关键回显：

```text
AP started!
AP IP address: 192.168.4.1
Connecting to WiFi.......
WiFi connected
IP Address: 192.168.137.202
target: 400
=== Edited File ===
[StepNum: 2 ] - {"T":400,"mode":1,"ap_ssid":"WAVEGO",...,"channel":1,"sta_ssid":"MotionPaw-Link",...}
Step replaced successfully.
```

（这里省略了凭据字段；机器狗上实际保存的是完整配置。）

## 验证

1. 配置后 WinRT：`OperationalState=On ClientCount=1`。
2. `ping 192.168.137.202`：3/3 回复，71–119 ms，平均 87 ms，TTL 64。
3. `GET http://192.168.137.202/`：HTTP 200，`text/html`，37223 bytes。
4. `GET http://192.168.137.202/js?json={"T":207}`：HTTP 200，
   `{"T":-207,"voltage":7.21745}`。
5. `motionpaw.robot.WavegoLink(..., "http:192.168.137.202")._send({"T":207})`
   返回 `{"T":-207,"voltage":7.21366}`，说明应用的机器人客户端可用新地址通信。
6. 用串口查询 `T=403` 返回 `192.168.137.202`；`T=402` 仍返回 `192.168.4.1`；
   `T=401` 显示 `boot` 里的 `T=400` 已变成上述 STA 配置。
7. 发送 `{"T":600}`（ESP32_REBOOT）后等待 10 秒：热点 `ClientCount=1`，
   同一 IP 的 `/js T=207` 仍 HTTP 200，`T=403` 仍返回 `192.168.137.202`。
   说明掉电重启后也会从 `boot` 自动重连，不依赖本次串口会话。

## 使用与边界

OpenMV 插回 USB 后从 `H:\main.py` 启动，自动连接同一个热点并获得
`192.168.137.99`。两路都通时可在 MotionPaw 中这样指定：

```bat
run.cmd --openmv-wifi 192.168.137.99:8081 --robot http:192.168.137.202
```

配置机器狗时 OpenMV 不在线；之后 OpenMV 上电并连入同一热点，桌面以
`--openmv-wifi 192.168.137.99:8081 --robot http:192.168.137.202` 启动，
已同时显示 OpenMV 实时分析并收到实体机器狗对应用 `T=111 STOP` 的硬件应答。
其中 STOP 是开局空闲画面一次瞬时迟到帧触发的自动停车，不是主动运动测试；
该误锁问题已在 Supervisor 中修正，详见 [OpenMV 验证记录](OPENMV_WIFI.md)。
机器狗自己的 AP 仍保留，如果电脑直接连 `WAVEGO`，旧地址 `http://192.168.4.1/` 仍可用。

本次只发送了网络配置与只读查询（`T=400/401/402/403/207/600`），没有发送任何
`T=111` 运动指令，也没有验证电机动作。热点已关闭“无设备时自动关闭”节能选项，
当前电脑是 WLAN 同时连接 5 GHz 校园网并广播 2.4 GHz 热点。
