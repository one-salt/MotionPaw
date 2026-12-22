# M2 USB 图像接入阶段报告

**日期：2026-12-18 ｜ 范围：OpenMV USB 取帧与既有 UI 接入**

## 本阶段交付

- 桌面新增 OpenMV USB 串口取流入口，默认 COM7，可在窗口和 `openmv.cmd` 指定。当前已启动该 UI 实例，输入来自实物 OpenMV。
- OpenMV 收到 `SNAP` 后采集一张 QVGA JPEG，回传帧号、宽高、字节数和图像。电脑端校验递增帧号、长度、尺寸并解码，然后运行随包 MediaPipe Pose Landmarker Lite 姿态模型。
- 新增 `openmv/motionpaw_stream_main.py` 相机专用板端程序。脚本不调用 P4/P5，不输出舵机 PWM。机器狗运动仍固定使用模拟器。
- pyserial 3.5 已加入锁定依赖并安装进项目 `.venv`。
- OpenMV 原 `main.py` 已备份到 `hardware_backup/openmv_main_original_20261218.py`，SHA-256 `F6F7967CFCAB605087647BA49F6C1B4FCD6FBD4B6E3B46B9330E335AFE36AFF1`。相机流程序已写入 `H:\main.py`，当前部署版本 SHA-256 `D50342C170D084EED5705201702D3B5D0CBF105E718319D4518C734E7BAC8A46`。

## 测试结果

| 测试 | 结果 | 证据范围 |
|---|---|---|
| OpenMV帧协议、JPEG解码、递增帧号和重放拒绝 | 3/3通过 | FakeSerial自动测试，不代表实机 |
| 全部 pytest 回归 | 72/72通过，48.18秒 | 含已有 M0/M1 和新增协议测试 |
| OpenMV板端脚本语法 | 经板端编译器检查通过 | OpenMV固件 4.6.20；执行时发现并修复 `ustruct.Struct` 不兼容，改用 `ustruct.pack` |
| 真实 USB 图传 + 笔记本人体姿态推理 | 524个唯一帧，约15.04秒；320×240；取帧中位24 ms、最大55 ms；取帧至姿态结果中位43 ms、最大83 ms | 短时实机烟测，不等于计划要求的A2十分钟验收，无P95统计 |
| 真实画面人物识别 | 有持续姿态模型输出，但当前画面候选点超出图像边界/可见度不足，全部拒绝为无效，没有确认有效人体骨架 | 真实相机当前视野，不构成人体手势准确率测试 |
| 机器狗/云台输出 | 0条实物运动命令；机器狗维持 STOP 模拟状态 | 没有实测舵机转向或机器狗运动 |

## 发现的问题与修复

1. 原板端脚本识别黄色色块并通过 P4/P5 控制舵机，没有 JPEG 图传。先将原脚本备份，再安装相机专用程序。
2. OpenMV MicroPython 4.6.20 不支持 `ustruct.Struct`，首次执行报错。改成逐帧调用 `ustruct.pack` 后，板端开始运行。
3. USB VCP 在 DTR 关闭时未向板端交付帧请求。主机适配器改为打开串口前启用 DTR，修复后真实收帧通过。
4. 软重启后设备回到 REPL 提示符，没有自行启动刚写入的 `main.py`。通过 REPL 显式执行 `exec(open('main.py').read())` 后图传运行。当前 UI 已接入该流。下一次断电/复位后的自动启动行为尚未实测。
5. 首次 venv 没有 pip，改用 uv 安装锁定的 pyserial 3.5，安装成功。

## 边界与后续

当前 UI 显示真实 OpenMV 画面并运行人体模型，机器人输出仍是虚拟的。短时帧率超过计划初始目标，但仍需按 A2 连续运行 10 分钟并统计 P95。真人手势 A3、机械双轴追踪 A4、云台/机器狗实物动作均未验证。原黄色目标舵机程序可从 `hardware_backup/openmv_main_original_20261218.py` 恢复。OpenMV板端运行方式与复位恢复见 `openmv/MOTIONPAW_OPENMV.md`。
