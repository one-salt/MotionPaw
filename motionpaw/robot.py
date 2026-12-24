"""In-memory /motion contract. Device time advances even if the PC disappears."""

from dataclasses import asdict, dataclass
from queue import Empty, Queue
from threading import Thread
from typing import Protocol

from .core import MOVE, REFRESH, TIMEOUT, TOKEN, WATCHDOG


# WAVEGO firmware runs these two T=112 routines synchronously inside the /js
# request.  Handshake is roughly 5 s and jump roughly 2 s; the normal 0.3 s
# drive deadline must not be used for them, and the GUI must not block on them.
SPECIAL_ACTIONS = {
    "HANDSHAKE": {"T": 112, "func": 2},
    "JUMP": {"T": 112, "func": 3},
}
SPECIAL_TIMEOUT = 10.0


def _probe_wavego(host, timeout=0.25):
    """Return the host only when the documented JSON endpoint answers like WAVEGO."""
    import json
    from urllib.parse import urlencode
    from urllib.request import urlopen

    query = urlencode({"json": json.dumps({"T": 1001}, separators=(",", ":"))})
    try:
        with urlopen(f"http://{host}/js?{query}", timeout=timeout) as response:
            reply = json.loads(response.read(512).decode("utf-8", "replace"))
    except Exception:
        return None
    return host if isinstance(reply, dict) and reply.get("T") == 1001 else None


def discover_wavego(prefix="192.168.137.", timeout=0.25, workers=32):
    """Find a WAVEGO STA on the laptop hotspot after DHCP moves its address."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    pool = ThreadPoolExecutor(max_workers=workers)
    futures = [pool.submit(_probe_wavego, f"{prefix}{n}", timeout) for n in range(2, 255)]
    try:
        for future in as_completed(futures):
            host = future.result()
            if host:
                return host
        return None
    finally:
        for future in futures:
            future.cancel()
        pool.shutdown(wait=False, cancel_futures=True)


@dataclass(frozen=True)
class Packet:
    op: str
    boot_id: int
    session: int
    seq: int
    token: int
    action: str


class Robot(Protocol):
    def send(self, packet: Packet, deadline_ms: int) -> None: ...
    def poll(self) -> dict | None: ...
    def cancel(self) -> None: ...


class VirtualDog:
    def __init__(self, emit, motion_ms=800):
        self.emit = emit
        self.motion_ms = motion_ms
        self.boot_id = 1
        self.serial = self.token = self.last_seq = self.updated = 0
        self.session = 0
        self.action = "STOP"
        self.started = None

    def clear(self, reason):
        if self.session:
            self.emit(
                "device_zero",
                reason=reason,
                action="STOP",
                since_update_ms=self.now - self.updated,
                session=self.session,
            )
        self.session = 0
        self.action = "STOP"
        self.started = None

    def tick(self, now):
        self.now = now
        if self.session and now - self.updated >= WATCHDOG:
            self.clear("device_watchdog")
        elif self.started is not None and now - self.started >= self.motion_ms:
            self.clear("device_limit")

    def reboot(self):
        self.clear("reboot")
        self.boot_id += 1

    def apply(self, p, now):
        self.tick(now)
        reason = ""
        if p.op == "STOP":
            self.clear("explicit_stop")
        elif p.op == "STATUS":
            pass
        elif p.boot_id != self.boot_id:
            reason = "boot"
        elif p.op == "ARM":
            if self.session or p.action != "HOLD" or p.seq <= self.last_seq:
                reason = "arm_denied"
            else:
                self.serial += 1
                self.session = self.serial
        elif p.op != "UPDATE" or not self.session or p.session != self.session:
            reason = "session"
        elif p.seq <= self.last_seq or p.token != self.token:
            reason = "replay"
        elif now - self.updated >= TOKEN:
            reason = "expired_token"
        elif p.action not in MOVE | {"HOLD"} or (
            self.started is not None and p.action != self.action
        ):
            reason = "action"
        if not reason and p.op in ("ARM", "UPDATE"):
            self.token += 1
            self.updated = now
            self.last_seq = p.seq
            self.action = p.action
            if self.action in MOVE and self.started is None:
                self.started = now
                self.emit("device_start", action=self.action, session=self.session)
        return {
            "ok": not reason,
            "reason": reason,
            "boot_id": self.boot_id,
            "session": self.session,
            "ack_seq": p.seq,
            "applied": self.action,
            "next_token": self.token if not reason and p.op in ("ARM", "UPDATE") else None,
        }


class SimLink:
    """One in-flight operation. STOP cancels waiting, not already travelling packets."""

    can_retarget_action = False
    can_special = True
    special_pending = False

    def __init__(self, dog, emit):
        self.dog, self.emit = dog, emit
        self.online = True
        self.drop = self.delay = False
        self.late = []
        self.pending = None
        self.seq = self.session = self.token = 0
        self.boot = dog.boot_id
        self.sent = -REFRESH
        self.retries = []

    def deliver_late(self, now):
        while self.late and now >= self.late[0][0]:
            _, packet = self.late.pop(0)
            self.emit("late_arrival", command_seq=packet.seq, **self.dog.apply(packet, now))

    def issue(self, now, op, action, valid_until=None):
        if op == "UPDATE" and (self.pending is not None or now >= valid_until):
            return "invalid_send"
        self.seq += 1
        packet = Packet(op, self.boot, self.session, self.seq, self.token, action)
        self.sent = now
        self.emit(
            "command",
            packet=asdict(packet),
            action=action,
            command_seq=self.seq,
            valid_until_ms=valid_until,
        )
        ack = None
        if self.online:
            if self.delay and action in MOVE:
                self.late.append((now + 100, packet))
                self.delay = False
            else:
                ack = self.dog.apply(packet, now)
                if self.drop and action in MOVE:
                    self.drop, ack = False, None
        self.emit(
            "response",
            command_seq=self.seq,
            latency_ms=0 if ack else None,
            response_type="sim_ack" if ack else "no_reply",
            ack=ack,
        )
        if op == "STOP":
            self.session = self.token = 0
            return
        if not ack:
            self.pending = now + TIMEOUT
            return
        if (
            not ack["ok"]
            or ack["ack_seq"] != packet.seq
            or ack["boot_id"] != self.boot
            or not ack["session"]
            or (op == "UPDATE" and ack["session"] != self.session)
            or ack["applied"] != action
            or not ack["next_token"]
        ):
            return "invalid_ack"
        self.session, self.token = ack["session"], ack["next_token"]

    def start_special(self, now, action):
        packet = SPECIAL_ACTIONS.get(action)
        if packet is None:
            return "unsupported_action"
        self.seq += 1
        self.sent = now
        self.emit(
            "command",
            packet=packet,
            action=action,
            command_seq=self.seq,
            valid_until_ms=None,
            one_shot=True,
        )
        self.emit(
            "response",
            command_seq=self.seq,
            latency_ms=0,
            response_type="sim_ack",
            ack={"ok": True, "applied": action, "reply": "simulated"},
            one_shot=True,
        )
        return None

    def stop(self, now):
        self.pending = None
        if self.retries:
            return  # already stopping, preserve original retry deadlines
        self.retries = [now + REFRESH, now + 2 * REFRESH]
        self.issue(now, "STOP", "STOP")

    def tick(self, now):
        if self.retries and now >= self.retries[0]:
            self.retries.pop(0)
            self.issue(now, "STOP", "STOP")
        if self.pending is not None and now >= self.pending:
            return "robot_timeout"
        if self.boot != self.dog.boot_id:
            self.boot = self.dog.boot_id
            return "robot_reboot"


class WavegoLink:
    """Protected high-level WAVEGO link using the documented T=111 command set.

    The stock robot has no Motion Paw session/token protocol. The PC therefore keeps
    the authorization state locally and sends only integer FB/LR values. A successful
    HTTP response or serial write means the interface accepted the packet, not that
    the robot has physically completed the motion.
    """

    # Each T=111 write fully specifies FB/LR, so a new hand gesture can replace
    # the direction atomically without an old in-flight motor command.
    can_retarget_action = True
    can_special = True

    ACTIONS = {
        "STOP": {"T": 111, "FB": 0, "LR": 0},
        "HOLD": {"T": 111, "FB": 0, "LR": 0},
        "FORWARD": {"T": 111, "FB": 1, "LR": 0},
        "LEFT": {"T": 111, "FB": 0, "LR": -1},
        "RIGHT": {"T": 111, "FB": 0, "LR": 1},
        "BACKWARD": {"T": 111, "FB": -1, "LR": 0},
    }

    def __init__(self, emit, endpoint, timeout=0.3):
        self.emit = emit
        self.endpoint = endpoint
        self.timeout = timeout
        self.online = True
        self.pending = None
        self.retries = []
        self.session = 0
        self.token = 0
        self.seq = 0
        self.boot = 1
        self.sent = -REFRESH
        self.last_response = None
        self.last_error = ""
        self.action = "STOP"
        self.special_job = None

    @property
    def special_pending(self):
        job = self.special_job
        return bool(job is not None and not job.get("reported", False))

    def _send(self, command, timeout=None):
        wait = self.timeout if timeout is None else timeout
        if self.endpoint.startswith("serial:"):
            import json
            import serial
            port = self.endpoint.partition(":")[2]
            with serial.Serial(port, baudrate=115200, timeout=wait, write_timeout=wait) as ser:
                ser.write((json.dumps(command, separators=(",", ":")) + "\n").encode())
                # The vendor examples do not require a response. Read a short optional line.
                reply = ser.readline().decode(errors="replace").strip()
                return reply or "write_ok"
        if self.endpoint.startswith("http:") or self.endpoint.startswith("https:"):
            import json
            from urllib.parse import urlencode
            from urllib.request import urlopen
            endpoint = self.endpoint
            if endpoint.startswith("http:") and not endpoint.startswith("http://"):
                endpoint = "http://" + endpoint.partition(":")[2]
            elif endpoint.startswith("https:") and not endpoint.startswith("https://"):
                endpoint = "https://" + endpoint.partition(":")[2]
            base = endpoint.rstrip("/") + "/js"
            query = urlencode({"json": json.dumps(command, separators=(",", ":"))})
            with urlopen(base + "?" + query, timeout=wait) as response:
                return response.read(512).decode(errors="replace") or f"HTTP {response.status}"
        raise ValueError("机器人地址应为 http:192.168.4.1 或 serial:COM20")

    def issue(self, now, op, action, valid_until=None):
        if op == "STOP":
            self.pending = None
            self.session = 0
            self.retries = [now + REFRESH, now + 2 * REFRESH]
            self._try_stop(now)
            return None
        if op == "ARM":
            action = "HOLD"
            self.session = max(1, self.session + 1)
        elif op != "UPDATE" or not self.session:
            return "session"
        if action not in self.ACTIONS:
            return "unsupported_action"
        if valid_until is not None and now >= valid_until:
            return "invalid_send"
        self.seq += 1
        self.sent = now
        try:
            reply = self._send(self.ACTIONS[action])
        except Exception as exc:
            self.online = False
            self.last_error = str(exc)
            self.emit("response", command_seq=self.seq, latency_ms=None, response_type="no_reply", ack=None, reason=self.last_error)
            return "robot_timeout"
        self.online = True
        self.last_response = reply
        self.pending = None
        self.action = action
        self.emit("command", packet=self.ACTIONS[action], action=action, command_seq=self.seq, valid_until_ms=valid_until)
        self.emit("response", command_seq=self.seq, latency_ms=0, response_type="hardware_ack", ack={"ok": True, "applied": action, "reply": reply})
        return None

    def start_special(self, now, action):
        """Start a blocking WAVEGO action without blocking control/rendering."""
        packet = SPECIAL_ACTIONS.get(action)
        if packet is None:
            return "unsupported_action"
        if self.special_pending:
            return "special_busy"
        if not self.online or self.retries:
            return "link_not_ready"
        self.seq += 1
        self.sent = now
        job = {
            "action": action,
            "packet": packet,
            "seq": self.seq,
            "done": False,
            "reported": False,
            "reply": "",
            "error": None,
            "timeout": SPECIAL_TIMEOUT,
        }
        self.special_job = job
        self.last_error = ""

        def work():
            try:
                job["reply"] = self._send(packet, timeout=job["timeout"])
            except Exception as exc:
                job["error"] = str(exc)
            finally:
                job["done"] = True

        Thread(target=work, name="wavego-special", daemon=True).start()
        return None

    def _try_stop(self, now):
        self.seq += 1
        self.sent = now
        try:
            reply = self._send(self.ACTIONS["STOP"])
            self.online = True
            self.last_response = reply
            self.action = "STOP"
            self.emit("command", packet=self.ACTIONS["STOP"], action="STOP", command_seq=self.seq, valid_until_ms=None)
            self.emit("response", command_seq=self.seq, latency_ms=0, response_type="hardware_ack", ack={"ok": True, "applied": "STOP", "reply": reply})
        except Exception as exc:
            self.online = False
            self.last_error = str(exc)
            self.emit("response", command_seq=self.seq, latency_ms=None, response_type="no_reply", ack=None, reason=self.last_error)

    def stop(self, now):
        self.issue(now, "STOP", "STOP")

    def tick(self, now):
        fault = None
        job = self.special_job
        if job is not None and job["done"] and not job["reported"]:
            job["reported"] = True
            if job["error"] is None:
                self.online = True
                self.last_response = job["reply"]
                self.emit(
                    "command",
                    packet=job["packet"],
                    action=job["action"],
                    command_seq=job["seq"],
                    valid_until_ms=None,
                    one_shot=True,
                )
                self.emit(
                    "response",
                    command_seq=job["seq"],
                    latency_ms=None,
                    response_type="hardware_ack",
                    ack={"ok": True, "applied": job["action"], "reply": job["reply"]},
                    one_shot=True,
                )
            else:
                self.online = False
                self.last_error = job["error"]
                self.emit(
                    "response",
                    command_seq=job["seq"],
                    latency_ms=None,
                    response_type="no_reply",
                    ack=None,
                    reason=self.last_error,
                    one_shot=True,
                )
                fault = "robot_timeout"
        if self.retries and now >= self.retries[0]:
            self.retries.pop(0)
            self._try_stop(now)
        elif fault is None and not self.online and now - self.sent >= 500:
            # The robot's control endpoint may be briefly unreachable.  Keep
            # retrying the safe STOP command (never the last motion) so the
            # link can recover without restarting MotionPaw.  A later fresh
            # hand gesture is still required to authorize any new motion.
            self._try_stop(now)
        return fault

    def cancel(self):
        self.pending = None


class AutoWavegoLink(WavegoLink):
    """Discover WAVEGO on its hotspot and follow DHCP changes while offline.

    Discovery runs in a daemon thread so a missing robot never blocks the UI
    or the control loop.  A discovered endpoint is only declared online after
    a safe STOP round-trip succeeds; an outage first retries that same address,
    then rescans the hotspot after a short grace period.
    """

    discovery_grace_ms = 1500
    discovery_interval_ms = 2000

    def __init__(self, emit, timeout=0.3, discover=None):
        super().__init__(emit, "", timeout)
        self.online = False
        self.discovering = False
        self.discovery_failures = 0
        self._discover = discover
        self._discovery_results = Queue()
        self._next_discovery_at = 0
        self._offline_since = None

    def _begin_discovery(self):
        if self.discovering:
            return
        self.discovering = True
        self.emit("robot_discovery", phase="scanning")

        def scan():
            try:
                host = (self._discover or discover_wavego)()
                self._discovery_results.put((host, ""))
            except Exception as exc:
                self._discovery_results.put((None, str(exc)))

        Thread(target=scan, name="wavego-discovery", daemon=True).start()

    def _consume_discovery(self, now):
        try:
            host, error = self._discovery_results.get_nowait()
        except Empty:
            return
        self.discovering = False
        self._next_discovery_at = now + self.discovery_interval_ms
        if host:
            endpoint = "http:" + host
            changed = endpoint != self.endpoint
            self.endpoint = endpoint
            self.online = False
            self.retries = []
            self._offline_since = now
            self.emit("robot_discovered", endpoint=endpoint, changed=changed)
            self._try_stop(now)
        else:
            self.discovery_failures += 1
            self.last_error = "WAVEGO discovery failed" + (": " + error if error else "")
            self.emit(
                "robot_discovery_failed",
                attempts=self.discovery_failures,
                reason=self.last_error,
            )

    def _try_stop(self, now):
        # Until a host has been found there is nowhere useful to send STOP.
        if not self.endpoint:
            return
        super()._try_stop(now)

    def tick(self, now):
        self._consume_discovery(now)
        if not self.endpoint:
            if not self.discovering and now >= self._next_discovery_at:
                self._begin_discovery()
            return None
        fault = super().tick(now)
        if self.online:
            self._offline_since = None
        elif self._offline_since is None:
            self._offline_since = now
        if (
            not self.online
            and not self.discovering
            and self._offline_since is not None
            and now - self._offline_since >= self.discovery_grace_ms
            and now >= self._next_discovery_at
        ):
            self._begin_discovery()
        return fault
