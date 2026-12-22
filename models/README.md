# 本地姿态模型

本项目使用 Google MediaPipe Pose Landmarker Lite，float16，固定版本 1，CPU VIDEO 模式，每帧最多两个候选人。文件为 pose_landmarker_lite.task，大小 5,777,746 字节。

~~~text
https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task
SHA-256  59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a
MD5      04a75ddf7c811ac7a1a4523266dd7d88
~~~

首次下载后 MD5 与发布端 HTTP ETag 一致，项目在源码中固定 SHA-256。加载前校验文件内容，失败时停止推理并提示。setup.cmd 调用 tools/model.py，在文件缺失或损坏时才尝试联网重新获取，经 SHA-256 校验后替换。正常启动使用随包文件。PowerShell 可从项目目录自行核对。

~~~powershell
Get-FileHash -Algorithm SHA256 models\pose_landmarker_lite.task
~~~

原作者与来源为 Google MediaPipe。模型使用条件以原发布方说明为准。Windows 运行包保留 Python LICENSE.txt 和依赖包的发行元数据及其随附许可文件。

## 手部模型

`gesture_recognizer.task` 使用 Google MediaPipe Gesture Recognizer float16 v1，8,373,440 字节。下载文件 MD5 与 Google Storage 的 ETag 一致。`setup.cmd` 校验两个模型并按需修复，推理不联网。

~~~text
https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task
SHA-256  97952348cf6a6a4915c2ea1496b4b37ebabc50cbbf80571435643c455f2b0482
MD5      4dbf485c473207651100a1895343f35a
~~~
