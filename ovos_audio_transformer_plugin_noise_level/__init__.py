"""Noise level: how loud is it in the room, in decibels?

An OpenVoiceOS audio transformer. While the listener waits for the wake word it
hands the room audio to audio transformers (``on_audio``); this one turns each
bit of it into one number, how loud it was, and drops the audio. Nothing is
recorded, kept or sent.

Skills ask it over the bus: ``ovos.noise.status`` for how loud it is, and
``ovos.noise.watch`` to be told when it gets louder than a limit and when it is
calm again. It says nothing by itself.

All its work is done as the audio arrives, without threads or timers of its
own, so it also runs where Python has no threads (Pyodide, as in Emkay).

Decibels: a microphone doesn't know how loud its own numbers are. Until it is
calibrated the plugin takes the quietest it has heard for a quiet room
(35 dB(A)) and counts from there: a guess, and said to be one (``calibrated``).
``ovos.noise.calibrate`` with what a sound level meter shows makes it right.
"""
from __future__ import annotations

import json
import os
import statistics
import time
from collections import deque
from pathlib import Path
from typing import Optional

import numpy as np
from ovos_bus_client.message import Message
from ovos_bus_names import on_both
from ovos_plugin_manager.templates.transformers import AudioTransformer
from ovos_utils.log import LOG

from ovos_audio_transformer_plugin_noise_level.meter import (
    DEAD_DB, QUIET_ROOM_DB, Limit, Loudness, QuietRoom, to_db)

PLUGIN_ID = "ovos-audio-transformer-plugin-noise-level"
#: OCP player state "playing" (ovos_utils.ocp.PlayerState.PLAYING)
OCP_PLAYING = 1
#: "how loud is it" is about this many of the last seconds
RECENT = 30
#: what was learned about the room is saved this often (seconds)
SAVE_EVERY = 600


def state_path() -> Path:
    from ovos_config.locations import get_xdg_data_save_path
    return Path(get_xdg_data_save_path()) / "noise-level" / "noise-level.json"


class NoiseLevelPlugin(AudioTransformer):
    """Config (``audio_transformers.ovos-audio-transformer-plugin-noise-level``):

    Being named in that section is the opt-in; "active": false turns it off.
    tail_seconds: measuring waits this long after the device itself made sound, default 2.
    repeat_seconds: while it stays too loud, ovos.noise.loud is sent again this often, default 5.
    """

    def __init__(self, config=None):
        super().__init__(PLUGIN_ID, 50, config or {})
        c = self.config
        self.tail_seconds = float(c.get("tail_seconds", 2))
        self.repeat_seconds = max(1, int(c.get("repeat_seconds", 5)))
        self.path = Path(c["state_file"]) if c.get("state_file") else state_path()
        self.loudness = Loudness(self.sample_rate)
        self.quiet = QuietRoom()
        self.offset: Optional[float] = None      # dB(A) = dBFS + offset, when calibrated
        self.watches = {}                        # id -> Limit
        self.recent = deque(maxlen=RECENT)       # the last seconds, dBFS
        self._energy = self._seconds = 0.0       # the second being measured
        self._speaking = self._recording = self._playing = False
        self._quiet_until = 0.0                  # monotonic: waiting out the device's own sound
        self._saved = time.monotonic()
        self._load()

    # ---- setup --------------------------------------------------------------

    def bind(self, bus=None):
        super().bind(bus)
        on = self.bus.on
        on("ovos.noise.status", self._on_status)
        on("ovos.noise.watch", self._on_watch)
        on("ovos.noise.unwatch", self._on_unwatch)
        on("ovos.noise.calibrate", self._on_calibrate)
        on("ovos.noise.forget", self._on_forget)
        # the old name and the ovos.* one (ovos-bus-names), once
        on_both(self.bus, "recognizer_loop:audio_output_start", lambda m: self._pause("_speaking", True))
        on_both(self.bus, "recognizer_loop:audio_output_end", lambda m: self._pause("_speaking", False))
        on_both(self.bus, "recognizer_loop:record_begin", lambda m: self._pause("_recording", True))
        on_both(self.bus, "recognizer_loop:record_end", lambda m: self._pause("_recording", False))
        on("ovos.common_play.player.state",
           lambda m: self._pause("_playing", m.data.get("state") == OCP_PLAYING))
        # a skill that was watching asks again: this listener doesn't know of it
        self.bus.emit(Message("ovos.noise.ready", {}, {"source": PLUGIN_ID}))

    def default_shutdown(self):
        self._save()

    # ---- state on disk: numbers only ------------------------------------------

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            LOG.warning(f"noise level: could not read {self.path}, starting fresh")
            return
        self.quiet = QuietRoom(data.get("quiet"))
        offset = data.get("offset")
        self.offset = float(offset) if isinstance(offset, (int, float)) else None

    def _save(self):
        self._saved = time.monotonic()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"offset": self.offset,
                                       "quiet": [round(c, 1) for c in self.quiet.counts]}), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            LOG.exception(f"noise level: could not save {self.path}")

    # ---- measuring ----------------------------------------------------------

    def on_audio(self, audio_data):
        """Room audio while waiting for the wake word: measured, and passed on untouched."""
        try:
            self.measure(audio_data)
        except Exception:
            LOG.exception("noise level: could not measure a chunk")
        return audio_data

    def measure(self, chunk: bytes):
        samples = np.frombuffer(chunk, dtype=np.int16)
        if len(samples) < 2 or self.paused():
            return
        seconds = len(samples) / float(self.sample_rate * max(1, self.channels))
        self._energy += self.loudness.power(samples) * seconds
        self._seconds += seconds
        if self._seconds >= 0.99:
            dbfs, seconds = to_db(self._energy / self._seconds), self._seconds
            self._energy = self._seconds = 0.0
            self._second(dbfs, seconds)

    def _second(self, dbfs: float, seconds: float):
        """About a second was measured: learn from it, and tell those who watch."""
        if dbfs < DEAD_DB:
            return                          # a muted microphone is not a quiet room
        self.quiet.add(dbfs, seconds)
        self.recent.append(dbfs)
        db = self.decibels(dbfs)
        for wid, limit in list(self.watches.items()):
            what = limit.second(db)
            if limit.levels:
                self._tell("level", wid, limit, db)
            if what in ("loud", "calm"):
                self._tell(what, wid, limit, db)
            elif what == "still" and db > limit.limit_db and limit.loud_seconds - limit.told >= self.repeat_seconds:
                self._tell("loud", wid, limit, db)      # not in a second that was quiet
        if time.monotonic() - self._saved > SAVE_EVERY:
            self._save()

    def _tell(self, what: str, wid: str, limit: Limit, db: float):
        if what == "loud":
            limit.told = limit.loud_seconds
        self.bus.emit(Message(f"ovos.noise.{what}", {
            "id": wid, "db": round(db), "limit_db": limit.limit_db, "loud": limit.loud,
            "seconds": limit.loud_seconds if limit.loud else 0}, {"source": PLUGIN_ID}))

    def decibels(self, dbfs: float) -> float:
        offset = self.offset if self.offset is not None else QUIET_ROOM_DB - self.quiet.dbfs()
        return max(0.0, dbfs + offset)

    # ---- the device's own sound doesn't count ----------------------------------

    def paused(self) -> bool:
        return (self._speaking or self._recording or self._playing
                or time.monotonic() < self._quiet_until)

    def _pause(self, flag: str, on: bool):
        if getattr(self, flag) and not on:
            self._quiet_until = time.monotonic() + self.tail_seconds
        setattr(self, flag, on)
        self._energy = self._seconds = 0.0   # half a second from before is no second

    # ---- the bus ----------------------------------------------------------------

    def status(self) -> dict:
        now = self.decibels(self.recent[-1]) if self.recent else None
        # the middle one of the last seconds: the question itself doesn't count much
        usual = self.decibels(statistics.median(self.recent)) if self.recent else None
        top = self.decibels(max(self.recent)) if self.recent else None
        return {
            "db": None if usual is None else round(usual),
            "now_db": None if now is None else round(now),
            "max_db": None if top is None else round(top),
            "calibrated": self.offset is not None,
            "paused": self.paused(),
            "watching": [{"id": wid, "limit_db": w.limit_db, "loud": w.loud}
                         for wid, w in self.watches.items()],
        }

    @staticmethod
    def _id(message) -> str:
        return str(message.data.get("id") or (message.context or {}).get("skill_id") or "default")

    def _on_status(self, message):
        self.bus.emit(message.response(self.status()))

    def _on_watch(self, message):
        """{id, limit_db, hold?, levels?}: tell ``id`` when it is louder than that."""
        data = message.data
        try:
            self.watches[self._id(message)] = Limit(data["limit_db"], hold=data.get("hold", 3),
                                                    levels=data.get("levels", False))
        except (KeyError, TypeError, ValueError):
            self.bus.emit(message.response({"error": "limit_db must be a number"}))
            return
        self.bus.emit(message.response(self.status()))

    def _on_unwatch(self, message):
        self.watches.pop(self._id(message), None)
        self.bus.emit(message.response(self.status()))

    def _on_calibrate(self, message):
        """{db}: a sound level meter beside the device shows this now."""
        try:
            db = float(message.data["db"])
        except (KeyError, TypeError, ValueError):
            db = -1.0
        error = None
        if not 20 <= db <= 120:
            error = "db must be from 20 to 120"
        elif not self.recent:
            error = "nothing heard yet"
        if error:
            self.bus.emit(message.response(dict(self.status(), error=error)))
            return
        self.offset = db - statistics.median(self.recent)
        self._save()
        LOG.info(f"noise level: calibrated, {db:.0f} dB(A) is {db - self.offset:.1f} dBFS")
        self.bus.emit(message.response(self.status()))

    def _on_forget(self, message):
        """Back to guessing: forget the calibration and what the room sounds like."""
        self.offset = None
        self.quiet = QuietRoom()
        self._save()
        self.bus.emit(message.response(self.status()))
