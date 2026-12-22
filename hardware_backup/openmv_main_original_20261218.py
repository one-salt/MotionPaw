#作者：淘宝龙飞智能车科技
#硬件：OPENMV4 H7 R1/R2 或 OPENMV4 H7 PLUS 和 龙飞OPENMV WIFI扩展板（该代码不含驱动WIFI扩展板的代码）
#固件版本：4.6.20
import sensor
import gc
from pyb import Pin, Timer
from pid import PID

Board = False  # 普通版本
if gc.mem_free() > 4000000:  # PLUS版本
    Board = True

# 设置P4为底盘舵机，P5为俯仰角舵机
p4 = Pin('P4', Pin.OUT_PP)
p5 = Pin('P5', Pin.OUT_PP)

# 乒乓球颜色阈值（可按需更改）
yellow_threshold = (46, 100, -39, 43, 36, 106)

# 误差阈值 小于该误差认为追踪到中心
error_threshold = 5

# 色块面积阈值 色块面积小于图像面积尺寸的x倍的色块被忽略
if Board is False:
    area_threshold = 12
else:
    area_threshold = 20

pan_pid = PID(p=0.03, i=0, imax=90)  # 脱机运行或者禁用图像传输，使用这个PID
tilt_pid = PID(p=0.01, i=0, imax=90)  # 脱机运行或者禁用图像传输，使用这个PID

sensor.reset()  # 初始化摄像头
sensor.set_pixformat(sensor.RGB565)  # RGB565图像格式
sensor.set_framesize(sensor.QVGA)  # 分辨率QVGA:320*240
sensor.set_auto_whitebal(False)  # 关闭自动白平衡
# sensor.set_auto_gain(False, gain_db=10)  # 关闭自动增益
sensor.skip_frames(10)


def find_max(blobs):  # 寻找最大的色块函数
    max_size = 0
    for blob in blobs:
        if blob[2]*blob[3] > max_size:
            max_blob = blob
            max_size = blob[2]*blob[3]
    # 色块面积阈值判断 滤除小的噪声色块
    if max_size > img.width()*img.height()/area_threshold/area_threshold:
        return max_blob
    else:
        return None


# 云台舵机初始回中角度
pan_angle = 90.0
tilt_angle = 90.0

# 云台舵机极限角度限制
pan_angle_limit = [30.0, 150.0]
tilt_angle_limit = [30.0, 150.0]

# P4引脚PWM控制底盘舵机定时器初始化配置=============================
p4_tim_pluse = Timer(12)
p4_tim_main = Timer(13, freq=50)


def P4_ISR0(t):
    p4.low()
    p4_tim_pluse.deinit()


def P4_ISR(t):
    psr = int(pan_angle*1000/9+5000) - 1
    p4.high()
    p4_tim_pluse.init(prescaler=psr, period=23)
    p4_tim_pluse.callback(P4_ISR0)


p4_tim_main.callback(P4_ISR)
# ===========================================================

# P5引脚PWM控制底盘舵机定时器初始化配置=============================
p5_tim_pluse = Timer(14)
p5_tim_main = Timer(15, freq=50)


def P5_ISR0(t):
    p5.low()
    p5_tim_pluse.deinit()


def P5_ISR(t):
    psr = int(tilt_angle*1000/9+5000) - 1
    p5.high()
    p5_tim_pluse.init(prescaler=psr, period=23)
    p5_tim_pluse.callback(P5_ISR0)


p5_tim_main.callback(P5_ISR)
# ===========================================================

while True:
    img = sensor.snapshot()
    blobs = img.find_blobs([yellow_threshold])
    if blobs:
        max_blob = find_max(blobs)
        if max_blob is None:  # 色块太小被滤掉 继续循环
            continue
        try:
            pan_error = max_blob.cx()-img.width()/2  # 计算底盘航向角误差和俯仰角误差
            tilt_error = max_blob.cy()-img.height()/2
            img.draw_rectangle(max_blob.rect())  # 色块画框
            img.draw_cross(max_blob.cx(), max_blob.cy())  # 画出色块中心
        except:
            pan_error = max_blob.cx-img.width()/2  # 计算底盘航向角误差和俯仰角误差
            tilt_error = max_blob.cy-img.height()/2
            img.draw_rectangle(max_blob)  # 色块画框
            img.draw_cross((max_blob.cx, max_blob.cy))  # 画出色块中心

        if pan_error < -error_threshold or pan_error > error_threshold:
            pan_output = pan_pid.get_pid(pan_error, 1)/2
            # 角度限制
            if (pan_angle - pan_output) < pan_angle_limit[0]:
                pan_angle = pan_angle_limit[0]
            elif (pan_angle - pan_output) > pan_angle_limit[1]:
                pan_angle = pan_angle_limit[1]
            else:
                pan_angle -= pan_output
            print("pan_angle=%d, pan_output=%d" % (pan_angle, pan_output))

        if tilt_error < -error_threshold or tilt_error > error_threshold:
            tilt_output = tilt_pid.get_pid(tilt_error, 1)  # PID计算输出
            # 角度限制
            if (tilt_angle + tilt_output) < tilt_angle_limit[0]:
                tilt_angle = tilt_angle_limit[0]
            elif (tilt_angle + tilt_output) > tilt_angle_limit[1]:
                tilt_angle = tilt_angle_limit[1]
            else:
                tilt_angle += tilt_output
            print("tilt_angle=%d, tilt_output=%d" % (tilt_angle, tilt_output))
