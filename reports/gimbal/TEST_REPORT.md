# 云台实测记录

日期：2026-12-18
设备：OpenMV，USB 串口 COM7（USB VID:PID 37C5:1204）
测试固件：`openmv/gimbal_test_main.py`，SHA-256 `24CA22B7279DBBF725F63B0843E9580CBEAF081BFCD498E03DDC18BDA77119F`

## 结果

已备份部署前的相机流程序至 `hardware_backup/openmv_camera_stream_pre_gimbal_20261218.py`，并将小角度云台测试固件写入 `H:\main.py`。测试程序只驱动 P4/P5，软件角度边界为 86–94 度，初始化中心为 90 度，变化速度为每 100 ms 一度。

COM7 实测命令序列如下。每步均收到 ACK，随后 STATUS 中的命令目标和软件角度一致。

| 轴 | 指令序列 | 串口结果 |
|---|---|---|
| P4 / PAN | 90→92→90→88→90 | 全部 ACK，状态角度逐步到达目标 |
| P5 / TILT | 90→92→90→88→90 | 全部 ACK，状态角度逐步到达目标 |

逐条串口记录见 `reports/gimbal/serial_log.json`。`STATUS` 是板端软件变量回报，不是编码器或外部量角器读数。因而实测确认了 COM7 命令链路、板端运行和 PWM 设定值变化，不能据此声称已计量确认实际角度精度或机械行程。建议观察到的轻微运动范围后，再进行人体跟随闭环调参。

## 问题与处理

1. 原相机流固件运行于 COM7 时未收到帧。
2. 原 QVGA 帧 `.compress()` 在该板上报 `Compression Failed!`。尝试相机 JPEG 模式时板端报 `Sensor control failed.`，改小分辨率后压缩仍失败。
3. 为隔离相机内存/压缩故障对舵机验证的影响，测试固件已切换为纯 P4/P5 控制。相机采帧未验证通过，已留档，不能将串口角度回报视作相机或机械反馈。

## 当前设备状态与恢复

OpenMV 当前 `H:\main.py` 为小角度 P4/P5 测试固件，测试序列最后回到 90 度中心。不要把它作为最终人体跟随程序使用。此前相机流备份在 `hardware_backup/openmv_camera_stream_pre_gimbal_20261218.py`，最初跟踪程序备份在 `hardware_backup/openmv_main_original_20261218.py`。相机流程序需要先单独修复并验证取帧，然后才能接入视觉闭环。

### 2026-12-18 后续状态更新

完成云台小角度测试后，纯舵机测试程序已另存为 `hardware_backup/openmv_gimbal_test_20261218.py`。`H:\\main.py` 已恢复为相机流文件，SHA-256 回到 `D50342C170D084EED5705201702D3B5D0CBF105E718319D4518C734E7BAC8A46`。但本次主机串口重连/软中断后，板端未回 REPL 提示符，也未响应 SNAP，桌面端新一轮取帧超时。因此当前状态是“相机流文件已恢复，板端进程是否运行未确认”，不可声称本轮相机复测成功。
