"""Local video and unmirrored MediaPipe Pose Landmarker pipeline."""

import hashlib
import math
from pathlib import Path

import cv2
import numpy as np

from .core import ROOT

MODEL = ROOT / "models" / "pose_landmarker_lite.task"
URL = "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task"
SHA256 = "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a"
STUDIO = ROOT / "samples" / "benchmark.avi"
JOINTS = (11, 13, 15, 12, 14, 16)


def model_bytes(path=MODEL, checksum=SHA256):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError("模型校验失败，请运行 setup.cmd")
    return data


class Landmarker:
    def __init__(self):
        import mediapipe as mp

        self.mp = mp
        v = mp.tasks.vision
        options = v.PoseLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_buffer=model_bytes()),
            running_mode=v.RunningMode.VIDEO,
            num_poses=2,
        )
        self.model = v.PoseLandmarker.create_from_options(options)
        self.face = cv2.CascadeClassifier(
            str(Path(cv2.data.haarcascades) / "haarcascade_frontalface_alt2.xml")
        )
        if self.face.empty():
            self.model.close()
            raise RuntimeError("OpenCV 人脸模型加载失败")

    def infer(self, bgr, timestamp):
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        image = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        result = self.model.detect_for_video(image, timestamp)
        h, w = bgr.shape[:2]
        heads = self.face.detectMultiScale(
            cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), scaleFactor=1.1, minNeighbors=5, minSize=(16, 16)
        )
        self.heads = [
            ((float(x + w / 2), float(y + h / 2)), (float(w), float(h))) for x, y, w, h in heads
        ]
        # Pose head landmarks cover profiles that a frontal Haar cascade misses.
        for points in result.pose_landmarks:
            visible = [p for p in points[:11] if (p.visibility or 0) >= 0.65 and 0 <= p.x <= 1 and 0 <= p.y <= 1]
            if len(visible) < 4:
                continue
            xs = [p.x*w for p in visible]
            ys = [p.y*h for p in visible]
            cx, cy = (min(xs)+max(xs))/2, (min(ys)+max(ys))/2
            fw, fh = max(16, (max(xs)-min(xs))*1.3), max(20, (max(ys)-min(ys))*1.8)
            if not any(math.dist((cx,cy), center) < max(fw, size[0]) for center, size in self.heads):
                self.heads.append(((cx,cy),(fw,fh)))
        return [
            [
                [float(points[i].x * w), float(points[i].y * h), float(points[i].visibility or 0)]
                for i in JOINTS
            ]
            for points in result.pose_landmarks
        ]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.model.close()


def open_source(source):
    if isinstance(source, str) and source.startswith("openmv:"):
        target = source.partition(":")[2].strip()
        if not target:
            raise ValueError(
                "请指定 OpenMV USB 串口（例如 openmv:COM7）"
                "或 Wi-Fi 地址（例如 openmv:tcp:192.168.4.5:8081）"
            )
        if target.startswith("tcp:"):
            from .openmv import OpenMVNetworkCapture, tcp_endpoint

            host, port = tcp_endpoint(target[4:])
            return OpenMVNetworkCapture(host, port)
        from .openmv import OpenMVCapture

        return OpenMVCapture(target)
    if type(source) is int:
        cap = cv2.VideoCapture(source)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    else:
        path = Path(source)
        if (
            str(path).startswith(("\\\\", "//"))
            or not path.is_file()
            or path.suffix.lower() not in {".avi", ".mp4", ".mov", ".mkv", ".webm", ".m4v"}
        ):
            raise ValueError("请使用本机视频文件")
        cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        raise OSError("无法打开相机或录像，请检查权限、设备编号与文件格式")
    return cap


def frame_data(image, people, seq, request, received, stream=1, epoch=0):
    h, w = image.shape[:2]
    return {
        "stream_id": stream,
        "seq": seq,
        "capture_id": seq,
        "epoch": epoch,
        "request_ms": request,
        "received_ms": received,
        "width": w,
        "height": h,
        "content_id": hashlib.blake2s(image.tobytes(), digest_size=12).hexdigest(),
        "people": people,
    }


def directions(pose):
    if not pose or pose.error or not pose.frame.people:
        return []
    arrows = []
    pts = pose.frame.people[0]
    for i in (1, 4):
        e, w = pts[i], pts[i + 1]
        dx, dy = w[0] - e[0], w[1] - e[1]
        if math.hypot(dx, dy) >= pose.span * 0.35 and abs(dx) >= pose.span * 0.25:
            arrows.append((w[0], w[1], math.atan2(dy, dx)))
    return arrows


def fps_of(cap):
    fps = cap.get(cv2.CAP_PROP_FPS)
    return fps if 1 <= fps <= 240 else 25
