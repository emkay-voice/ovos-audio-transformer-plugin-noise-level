"""The meter's sums, and the plugin on a FakeBus."""
import json
import time

import numpy as np
import pytest
from ovos_bus_client.message import Message
from ovos_utils.fakebus import FakeBus

import ovos_audio_transformer_plugin_noise_level as nl
from ovos_audio_transformer_plugin_noise_level.meter import Limit, Loudness, QuietRoom, to_db

RATE = 16000


def sine(freq, dbfs, n=RATE):
    amp = 10 ** (dbfs / 20) * np.sqrt(2)
    return (np.sin(2 * np.pi * freq * np.arange(n) / RATE) * amp * 32767).astype(np.int16)


@pytest.fixture
def make(tmp_path):
    def _make(**cfg):
        p = nl.NoiseLevelPlugin({"state_file": str(tmp_path / "noise.json"), "tail_seconds": 0, **cfg})
        bus = FakeBus()
        p.sent = []
        for kind in ("ready", "level", "loud", "calm"):
            bus.on(f"ovos.noise.{kind}", p.sent.append)
        p.bind(bus)
        return p
    return _make


def hear(p, dbfs, seconds, chunk=1600):
    """A 1 kHz tone, in chunks: what the A curve leaves as it is."""
    sound = sine(1000, dbfs, chunk).tobytes()
    for _ in range(round(seconds * RATE / chunk)):
        assert p.on_audio(sound) is sound


def ask(p, what, **data):
    answers = []
    p.bus.once(f"ovos.noise.{what}.response", answers.append)
    p.bus.emit(Message(f"ovos.noise.{what}", data))
    return answers[0].data


# ---- the sums ----------------------------------------------------------------

@pytest.mark.parametrize("freq,weight", [(100, -19.1), (250, -8.6), (1000, 0.0), (4000, 1.0)])
def test_a_weighting(freq, weight):
    """The A curve's own table values, for a tone at -20 dBFS."""
    assert to_db(Loudness(RATE).power(sine(freq, -20))) == pytest.approx(-20 + weight, abs=0.3)


@pytest.mark.parametrize("n", [1024, 1280, 5120])
def test_same_level_in_every_listeners_chunks(n):
    assert to_db(Loudness(RATE).power(sine(1000, -30, n))) == pytest.approx(-30, abs=0.3)


def test_a_quiet_room_is_learned():
    q = QuietRoom()
    assert q.dbfs() == -65                       # the guess, before anything was heard
    for _ in range(60):
        q.add(-78)
    assert q.dbfs() == -78                       # quieter: known at once
    for _ in range(60):
        q.add(-30)
    assert q.dbfs() == -78                       # noise doesn't move it


def test_a_class_that_only_makes_noise_is_not_quiet_right_away():
    q = QuietRoom()
    for _ in range(600):
        q.add(-35)
    assert q.dbfs() == -65


def test_a_slammed_door_is_not_loud_but_talk_with_breaks_is():
    door = Limit(60)
    assert [door.second(x) for x in (40, 95, 40, 40, 40)] == [None] * 5
    talk = Limit(60)
    assert [talk.second(x) for x in (70, 50, 70, 70)] == [None, None, None, "loud"]
    assert talk.second(59) == "still"            # just under is not calm yet
    assert [talk.second(50) for _ in range(3)] == ["still", "still", "calm"]


# ---- the plugin ----------------------------------------------------------------

def test_says_it_is_there(make):
    assert [m.msg_type for m in make().sent] == ["ovos.noise.ready"]


def test_how_loud(make):
    p = make()
    assert ask(p, "status")["db"] is None        # nothing heard yet
    hear(p, -65, 10)
    s = ask(p, "status")
    assert s["db"] == 35 and s["calibrated"] is False
    hear(p, -40, 3)                              # someone asks
    s = ask(p, "status")
    assert s["db"] == 35 and s["now_db"] == 60 and s["max_db"] == 60


def test_watching(make):
    p = make()
    ask(p, "watch", id="me", limit_db=55)
    hear(p, -65, 5)
    assert len(p.sent) == 1                      # nothing to tell
    hear(p, -40, 3)
    assert p.sent[-1].msg_type == "ovos.noise.loud"
    assert p.sent[-1].data == {"id": "me", "db": 60, "limit_db": 55, "loud": True, "seconds": 3}
    hear(p, -40, 5)
    assert [m.data["seconds"] for m in p.sent[1:]] == [3, 8]      # told again
    hear(p, -65, 5)
    assert p.sent[-1].msg_type == "ovos.noise.calm" and p.sent[-1].data["loud"] is False
    ask(p, "unwatch", id="me")
    n = len(p.sent)
    hear(p, -40, 5)
    assert len(p.sent) == n


def test_not_said_to_be_loud_in_a_second_that_was_quiet(make):
    p = make()
    ask(p, "watch", id="me", limit_db=55)
    hear(p, -40, 6)
    hear(p, -65, 2)                              # the eighth second is due, but it is quiet
    assert [m.data["seconds"] for m in p.sent[1:]] == [3]
    hear(p, -40, 1)
    assert [m.data["seconds"] for m in p.sent[1:]] == [3, 9]


def test_levels_only_for_those_who_ask(make):
    p = make()
    ask(p, "watch", id="a", limit_db=55)
    ask(p, "watch", id="b", limit_db=80, levels=True)
    hear(p, -65, 2)
    assert [(m.msg_type, m.data["id"]) for m in p.sent[1:]] == [("ovos.noise.level", "b")] * 2


def test_a_watch_without_a_limit_is_refused(make):
    p = make()
    assert "error" in ask(p, "watch", id="me")
    assert p.watches == {}


def test_calibrating_is_remembered(make):
    p = make()
    assert "error" in ask(p, "calibrate", db=60)      # nothing heard yet
    hear(p, -50, 10)
    assert "error" in ask(p, "calibrate", db=500)
    assert ask(p, "calibrate", db=62)["db"] == 62
    again = make()
    hear(again, -40, 5)
    assert ask(again, "status")["db"] == 72 and ask(again, "status")["calibrated"]
    assert ask(again, "forget")["calibrated"] is False


@pytest.mark.parametrize("start,end", [
    ("recognizer_loop:audio_output_start", "recognizer_loop:audio_output_end"),
    ("recognizer_loop:record_begin", "recognizer_loop:record_end")])
def test_its_own_voice_does_not_count(make, start, end):
    p = make()
    p.bus.emit(Message(start))
    hear(p, -10, 3)
    assert not p.recent
    p.bus.emit(Message(end))
    hear(p, -60, 3)
    assert len(p.recent) == 3


def test_music_does_not_count_and_the_tail_is_waited_out(make):
    p = make(tail_seconds=60)
    p.bus.emit(Message("ovos.common_play.player.state", {"state": 1}))
    hear(p, -10, 2)
    p.bus.emit(Message("ovos.common_play.player.state", {"state": 0}))
    hear(p, -10, 2)
    assert not p.recent and p.paused()


def test_a_muted_microphone_is_not_a_quiet_room(make):
    p = make()
    p.on_audio(np.zeros(RATE * 5, dtype=np.int16).tobytes())
    assert not p.recent and p.quiet.dbfs() == -65


def test_only_numbers_are_kept(make):
    p = make()
    hear(p, -40, 5)
    p.default_shutdown()
    saved = json.loads(p.path.read_text())
    assert set(saved) == {"offset", "quiet"} and all(isinstance(c, float) for c in saved["quiet"])


def test_it_is_light(make):
    """Measuring a second of sound takes far less than a hundredth of one."""
    p = make()
    hear(p, -50, 5)
    start = time.perf_counter()
    hear(p, -50, 60)
    assert time.perf_counter() - start < 0.6
