"""Drive motion from track time and short-term changes in mpv's decoded RMS."""

from collections import deque


class Pulse:
    def __init__(self):
        self.key = None
        self.samples = deque(maxlen=60)
        self.floor = self.energy = self.offset = 0.0
        self.last = 0.0
        self.hit = -1.0

    def sample(self, state):
        pos = float(state.get("pos") or 0)
        key = state.get("token"), state.get("seek_seq")
        if key != self.key or pos < self.last - .1:
            self.__init__()
            self.key = key
            self.last = pos
        if state.get("paused"):
            return self.last + self.offset, self.last - self.hit < .18
        dt = max(0, min(.08, pos - self.last))
        self.last = pos
        meter = state.get("meter") or {}
        try:
            db = float(meter.get("lavfi.astats.Overall.RMS_level", "-inf"))
        except (ValueError, TypeError):
            db = -100
        # mpv evaluates filters upstream of its audio output buffer.
        self.samples.append((pos + .32, min(1, max(0, (db + 48) / 40))))
        while self.samples and self.samples[0][0] <= pos:
            self.energy = self.samples.popleft()[1]
        if state.get("muted") or state.get("vol") == 0:
            self.samples.clear()
            self.energy = 0
            self.hit = -1
        if self.energy > max(.16, self.floor + .12) and pos - self.hit > .36:
            self.hit = pos
        self.floor += (self.energy - self.floor) * min(1, dt * 6)
        age = pos - self.hit
        self.offset += dt * (1.05 * max(0, 1 - age / .25) + .16 * self.energy)
        return pos + self.offset, age < .18
