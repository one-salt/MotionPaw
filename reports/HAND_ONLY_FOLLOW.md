# 纯手部模式：只追手，不恢复人体姿态

## 需求与边界

用户要保留 `hand_only = true`：不加载肩颈、脸部或人体姿态模型，也不显示人体骨架；但希望在纯手部模式下仍能让 OpenMV 云台跟随手的位置。跟随必须是显式开启的按钮，不能在启动或换源时自动打开。

## 实现

- `motionpaw/tracking.py::HandTracker` 是独立的手部取景跟踪器。画面中只有一只手时，第一帧就锁定并给出锁定目标；不会套用人体跟踪器对“同一人”的 500 ms 身份确认或关联半径。之后按上一帧手的位置在可见手之间选最近的一只，即使实际平移量大于原来的固定关联半径也能持续跟随。
- 暂时丢手时保留跟踪器与云台最后角度，状态显示“手部暂时丢失，保持云台”；手重新出现时接着选最近的一只。同时出现多只相距较远的手时保持歧义，不猜目标：界面提示点击候选框，选定后锁定。`reset()` 清除锁定，供重新开启跟随或手动改角度时使用。
- `motionpaw/runtime.py` 在 `hand_only` 下创建 `HandTracker` 而非 `TargetTracker`。候选只从经过 `HandPreview` One-Euro 平滑的 `row["hands"]` 构造，`people`、`faces` 都传入空列表。因此即使工作线程的旧数据里错误带有身体关键点，也不会参与纯手部取景。只有已经锁定才把角度写入 `track_gimbal` 并发送“设定水平/俯仰”命令；追手和机器狗运动授权完全独立。
- `motionpaw/desktop.py` 在纯手部模式显示 **启用追手（实物 30°–150° / 模拟）** 按钮，文案随开关切换为 **关闭追手**；切换视频源或运行时更新提示。提示和底部状态明确写出“只跟随平滑后的手部关键点，不启用肩颈或人体模型”。原来的选择操作者、启用手势等姿态控件仍保持隐藏。
- 默认 `config.toml` 的 `hand_only = true` 未改；打开桌面时追手默认关闭，避免程序一启动就拿舵机追逐视野中的手。完整 `hand_only = false` 的人体/头肩/手部跟踪路径仍保留。

## 验证

- 自动化：`.venv\Scripts\python.exe -m pytest -q` → **206 passed**（20.50 s）。新增覆盖：
  - `tests/test_tracking.py::test_hand_tracker_acquires_immediately_and_follows_the_same_visible_hand`：单手首帧立即跟随、大位移保持、两手时选最近、丢失保持、重现、双手歧义与点选。
  - `tests/test_hands.py::test_hand_only_follow_starts_on_one_hand_without_pose_model`：桌面按钮可见且默认关闭；点开后单手驱动模拟云台；禁止构造人体 Landmarker；不含人体候选或姿态框。
  - 原有纯手部预览、手控与换源测试也覆盖了启用追手后的状态和关闭按钮。
- 实机烟测：新代码桌面运行 `runs/87ba603bb0f34b3385a628606f372f15`，OpenMV Wi-Fi 320×240 实时视频。点击“启用追手”后，日志中 `tracking.target_source` 为“手部”，短暂遮挡期间变为“手部暂时丢失，保持云台”，重现后又恢复“手部跟随中”；`tracking` 明确 `hardware_output = true`、`pan_set` 约 67°、`tilt_set` 约 69–70°（起始约 90°/90°），界面随后显示 OpenMV 回报的“板端设定回报 水平 70° 俯仰 76°”（手移动时也曾回报 88°/87°）。画面为 `Hands only`，没有人体骨架叠加；本轮验证的是**云台角度设定回报**，不等同于舵机实际到达精度。该次运行中机器狗本身曾出现 `robot_timeout`，所以没有把追手验证当成机器狗四足运动的验收。
