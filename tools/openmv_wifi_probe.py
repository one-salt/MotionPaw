"""Connect to motionpaw_wifi_main.py and verify fresh frames over TCP."""

import argparse
import time

from motionpaw.openmv import OpenMVNetworkCapture, tcp_endpoint


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check OpenMV Wi-Fi JPEG capture and gimbal replies")
    parser.add_argument("endpoint", help="OpenMV IP[:PORT], for example 192.168.4.5:8081")
    parser.add_argument("--frames", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=2.0)
    parser.add_argument("--save", help="write the last received frame here")
    args = parser.parse_args(argv)
    if args.frames < 1:
        parser.error("--frames must be at least 1")
    try:
        host, port = tcp_endpoint(args.endpoint)
        started = time.monotonic()
        cap = OpenMVNetworkCapture(host, port, args.timeout)
        print(f"Connected to OpenMV Wi-Fi {host}:{port}")
        try:
            for index in range(args.frames):
                t0 = time.monotonic()
                ok, frame = cap.read()
                elapsed_ms = (time.monotonic() - t0) * 1000
                if not ok:
                    raise RuntimeError("No frame received")
                print(
                    f"frame {index + 1}: {frame.shape[1]}x{frame.shape[0]} {frame.dtype} "
                    f"{elapsed_ms:.1f} ms  id={cap.last_capture_id}  gimbal={cap.gimbal_angles}"
                )
                if args.save and index == args.frames - 1:
                    import cv2

                    if not cv2.imwrite(args.save, frame):
                        raise OSError(f"Cannot write {args.save}")
                    print("Saved", args.save)
        finally:
            cap.release()
    except (OSError, ValueError, TimeoutError) as exc:
        parser.exit(1, f"OpenMV Wi-Fi probe failed: {exc}\n")
    total = time.monotonic() - started
    print(f"OK: {args.frames} frames in {total:.2f} s ({args.frames / total:.1f} fps)")


if __name__ == "__main__":
    main()
