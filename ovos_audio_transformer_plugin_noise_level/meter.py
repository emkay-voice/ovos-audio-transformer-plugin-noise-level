"""The sums behind the noise meter: how loud a piece of sound is, what a quiet
room sounds like through this microphone, and whether a limit is kept.

Plain arithmetic, no OVOS and no clock of its own, so it is easy to test.
"""
from __future__ import annotations

import math
from collections import deque
from typing import Optional

import numpy as np

#: below this there is no sound at all (a muted microphone), not a quiet room
DEAD_DB = -95.0
#: what a quiet room measures on a real sound level meter, dB(A)
QUIET_ROOM_DB = 35.0
#: a quiet room through an ordinary microphone, dBFS, until this one is learned
QUIET_GUESS_DBFS = -65.0
#: that guess counts as this many seconds of listening
GUESS_SECONDS = 60.0
#: the quietest part of what was heard is the room when it is quiet
QUIET_PART = 0.05
#: what was heard counts half after about this many seconds of listening (a week)
HALF_LIFE = 7 * 86400.0
#: histogram bins, 1 dB wide, from here to 0 dBFS
LOWEST_DBFS = -100


def _a_weights(n: int, rate: int) -> np.ndarray:
    """How much each frequency counts (IEC 61672's A curve, as power): about
    as ears hear it, so a rumbling ventilator counts less than voices."""
    f2 = np.fft.rfftfreq(n, 1.0 / rate) ** 2
    ra = (12194.0 ** 2 * f2 ** 2) / (
        (f2 + 20.6 ** 2) * np.sqrt((f2 + 107.7 ** 2) * (f2 + 737.9 ** 2)) * (f2 + 12194.0 ** 2))
    weights = (ra * 10 ** (2.0 / 20)) ** 2
    weights[1:-1 if n % 2 == 0 else None] *= 2      # the half of the spectrum rfft leaves out
    return weights


class Loudness:
    """The A-weighted power of 16-bit sound; 1.0 is full scale."""

    def __init__(self, rate: int = 16000):
        self.rate = rate
        self._tables = {}

    def power(self, samples: np.ndarray) -> float:
        n = len(samples)
        if n not in self._tables:       # a listener's chunks are all the same length
            window = np.hanning(n).astype(np.float32)
            self._tables = {n: (window, _a_weights(n, self.rate) / (n * float(np.sum(window ** 2))))}
        window, weights = self._tables[n]
        spectrum = np.fft.rfft(samples.astype(np.float32) * (window / 32768.0))
        return float(np.dot(spectrum.real ** 2 + spectrum.imag ** 2, weights))


def to_db(power: float) -> float:
    return 10.0 * math.log10(max(power, 1e-12))


class QuietRoom:
    """Learns what quiet sounds like here: the quietest twentieth of all that
    was heard, as a histogram with one number per dB. Old listening fades."""

    def __init__(self, counts=None):
        n = -LOWEST_DBFS + 1
        if isinstance(counts, list) and len(counts) == n:
            self.counts = [max(0.0, float(c)) for c in counts]
        else:
            self.counts = [0.0] * n
            self.counts[round(QUIET_GUESS_DBFS) - LOWEST_DBFS] = GUESS_SECONDS

    def add(self, dbfs: float, seconds: float = 1.0):
        i = min(len(self.counts) - 1, max(0, round(dbfs) - LOWEST_DBFS))
        self.counts[i] += seconds
        if sum(self.counts) > 2 * HALF_LIFE:
            self.counts = [c / 2 for c in self.counts]

    def dbfs(self) -> float:
        want, seen = QUIET_PART * sum(self.counts), 0.0
        for i, c in enumerate(self.counts):
            seen += c
            if c and seen >= want:
                return float(i + LOWEST_DBFS)
        return QUIET_GUESS_DBFS


class Limit:
    """Someone wants to know when the room is louder than ``limit_db``.

    It is loud when ``hold`` of the last ``hold + 1`` seconds were over the
    limit, so a door that slams doesn't count, but voices with small breaks
    do. It is calm again when that many were ``margin`` dB under it.
    """

    def __init__(self, limit_db: float, hold: int = 3, margin: float = 2.0, levels: bool = False):
        self.limit_db = float(limit_db)
        self.hold = max(1, int(hold))
        self.margin = float(margin)
        self.levels = bool(levels)
        self.loud = False
        self.loud_seconds = 0
        self.told = 0           # loud_seconds when it was last said to be loud
        self._last = deque(maxlen=self.hold + 1)

    def second(self, db: float) -> Optional[str]:
        """One second went by at ``db``. Returns "loud" or "calm" when that
        changed, "still" while it stays loud, else None."""
        self._last.append(db)
        if not self.loud:
            if sum(x > self.limit_db for x in self._last) >= self.hold:
                self.loud, self.loud_seconds = True, self.hold
                return "loud"
            return None
        self.loud_seconds += 1
        if sum(x <= self.limit_db - self.margin for x in self._last) >= self.hold:
            self.loud = False
            return "calm"
        return "still"
