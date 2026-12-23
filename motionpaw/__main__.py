import argparse

from .core import ROOT, settings
from .samples import FAULTS, demo, failure
from .simulation import Simulation, read_rows, save


def main(argv=None):
    parser = argparse.ArgumentParser(description="Motion Paw M1 | offline simulation only")
    parser.add_argument("--mode", choices=["sim", "replay", "bench", "live"], default="sim")
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--camera", type=int)
    parser.add_argument("--openmv", metavar="PORT", help="OpenMV USB VCP port, for example COM7")
    parser.add_argument(
        "--openmv-wifi",
        metavar="HOST[:PORT]",
        help="OpenMV Wi-Fi TCP endpoint, for example 192.168.4.5:8081",
    )
    parser.add_argument(
        "--robot",
        metavar="ENDPOINT",
        help="WAVEGO endpoint: auto (laptop hotspot STA), http:HOST or serial:COM20",
    )
    parser.add_argument("--input")
    parser.add_argument("--fault", choices=FAULTS)
    parser.add_argument("--config", default=ROOT / "config.toml")
    parser.add_argument("--out", default=ROOT / "runs")
    args = parser.parse_args(argv)
    if args.mode in ("bench", "live"):
        parser.error("M1: BENCH and LIVE disabled. No hardware connections available.")
    if (
        args.desktop
        or args.camera is not None
        or args.openmv is not None
        or args.openmv_wifi is not None
        or args.robot
    ):
        if (
            args.fault
            or sum(
                x is not None for x in (args.camera, args.openmv, args.openmv_wifi)
            ) > 1
            or (
                any(
                    x is not None
                    for x in (args.camera, args.openmv, args.openmv_wifi)
                )
                and args.input
            )
            or (args.mode == "replay" and not args.input)
        ):
            parser.error("choose desktop simulation, a local video or a camera")
        try:
            from .desktop import launch
            from .media import STUDIO

            source = (
                args.camera if args.camera is not None else
                f"openmv:{args.openmv}" if args.openmv is not None else
                f"openmv:tcp:{args.openmv_wifi}" if args.openmv_wifi is not None else
                (args.input or "sim")
            )
            if source == "studio":
                source = STUDIO
            robot_endpoint = args.robot
            if robot_endpoint == "auto":
                from .robot import discover_wavego

                found = discover_wavego()
                if not found:
                    parser.error(
                        "WAVEGO not found on the MotionPaw hotspot. Keep it powered, "
                        "join the laptop hotspot, or pass --robot http:HOST."
                    )
                robot_endpoint = "http:" + found
                print(f"WAVEGO discovered at {robot_endpoint}", flush=True)
            return launch(settings(args.config), args.out, source, robot_endpoint)
        except (ImportError, OSError, ValueError, KeyError) as exc:
            parser.error(f"Check setup.cmd and config.toml: {exc}")
    if (args.mode == "replay") != bool(args.input) or (args.input and args.fault):
        parser.error("use --mode replay --input FILE or --mode sim [--fault NAME]")
    print("Motion Paw M1 | SIMULATION ONLY |", args.mode.upper())
    try:
        sim = Simulation(settings(args.config))
        rows = (
            read_rows(args.input) if args.input else failure(args.fault) if args.fault else demo()
        )
        sim.run(rows)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
    ) as e:
        parser.error(f"invalid input/config: {e}")
    for event in sim.log:
        if event["event"] in (
            "transition",
            "device_start",
            "device_zero",
            "new_stream",
            "pc_terminated",
            "reject",
        ):
            print(
                f"{event['ms']:5} ms  {event['state']:9} {event['event']:14}",
                event.get("reason", event.get("action", "")),
            )
    print("Virtual dog output:", sim.dog.action)
    try:
        print("Log:", save(sim, args.mode, args.out) / "events.jsonl")
    except OSError as e:
        parser.error(f"log write failed after simulation: {e}")


if __name__ == "__main__":
    main()
