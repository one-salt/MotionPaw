# OpenMV 连接 WAVEGO 热点

当前 USB 图传脚本使用 USB_VCP，默认不会连接 Wi-Fi。先用 `wavego_wifi_join_test.py` 验证 H7 + WINC1500 能加入 WAVEGO 热点。

## 操作步骤

1. 机器狗开机并保持热点开启。
2. 确认机器狗热点名称和密码。不要把密码写入仓库文件。
3. 电脑通过 Wi-Fi 连接 `WAVEGO`。电脑访问 `http://192.168.4.1/` 能看到 `WAVEGO_PRO_WEB` 页面时，说明热点可达。
4. 将 `wifi_config.example.py` 复制到 OpenMV 文件系统并改名为 `wifi_config.py`，在设备本地填入热点名称和密码。打开 `wavego_wifi_join_test.py`。
5. 点击运行，串口终端应显示 `WIFI_CONNECTED`、IP 和网关。
6. 如果显示 `WIFI_FAILED`，先检查扩展板插接、2.4 GHz 热点、密码和 OpenMV 固件是否支持 `network.WINC()`。

这个测试只连接网络，不发送机器狗运动命令，也不驱动云台。

## 重要说明

当前 `motionpaw_follow_main.py` 仍然通过 USB 传图和控制云台。OpenMV 加入热点后，桌面程序不会自动改用 Wi-Fi 图传。下一步需要给 OpenMV 增加 TCP/MJPEG 网络服务，并给桌面端增加对应的网络视频源，才能真正通过热点传输画面。
