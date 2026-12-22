class Gimbal:
    """Instant simulated acknowledgements. Values represent setpoints only."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.fixed_view = False
        self.angles = [0.0, 0.0]
        self.hold()

    def hold(self):
        self.previous = None
        self.errors = [None, None]
        self.active = [False, False]
        self.limit_since = [None, None]

    def target(self):
        # For a fixed desktop source, project the virtual optical axis back into
        # the original image. Linear field-of-view approximation for simulation.
        if not self.fixed_view:
            return (0.5, 0.48)
        return (
            0.5 + self.angles[0] * self.cfg["pan_sign"] / 80,
            0.48 + self.angles[1] * self.cfg["tilt_sign"] / 60,
        )

    def update(self, pose):
        f = pose.frame
        t = f.request_ms
        dt = 0 if self.previous is None else min(0.15, (t - self.previous) / 1000)
        self.previous = t
        tx, ty = self.target()
        for i, (axis, size, target) in enumerate((("pan", f.width, tx), ("tilt", f.height, ty))):
            raw = pose.center[i] / size - target
            old = self.errors[i]
            e = self.errors[i] = raw if old is None else 0.35 * raw + 0.65 * old
            if abs(e) <= 0.05:
                self.active[i] = False
            elif abs(e) >= 0.08:
                self.active[i] = True
            cap, limit = self.cfg["speed"], self.cfg[axis + "_limit"]
            speed = max(-cap, min(cap, self.cfg["gain"] * e)) if self.active[i] else 0
            delta = self.cfg[axis + "_sign"] * speed * dt
            angle = self.angles[i] = max(-limit, min(limit, self.angles[i] + delta))
            if abs(angle) < limit or angle * delta <= 0:
                self.limit_since[i] = None
            elif self.limit_since[i] is None:
                self.limit_since[i] = t
        return any(s is not None and t - s >= 500 for s in self.limit_since)
