# <img src='https://raw.githubusercontent.com/emkay-voice/ovos-audio-transformer-plugin-noise-level/main/icon.png' card_color='#3949AB' width='50' height='50' style='vertical-align:bottom'/> ovos-audio-transformer-plugin-noise-level

An [OpenVoiceOS](https://openvoiceos.org) audio transformer that knows how loud it is in the room, in decibels, and tells a skill when it is louder than it should be. Made for [Emkay](https://emkay.ai), works on any OpenVoiceOS.

It says nothing by itself. [Inside Voice](https://github.com/emkay-voice/ovos-skill-inside-voice) is the skill that talks: *"how loud are we?"*, *"keep an eye on the noise"*.

[![Build](https://github.com/emkay-voice/ovos-audio-transformer-plugin-noise-level/actions/workflows/publish.yml/badge.svg)](https://github.com/emkay-voice/ovos-audio-transformer-plugin-noise-level/actions/workflows/publish.yml)
[![PyPI version](https://img.shields.io/pypi/v/ovos-audio-transformer-plugin-noise-level.svg)](https://pypi.org/project/ovos-audio-transformer-plugin-noise-level/)

## Only loudness, nothing else

- While the listener waits for the wake word, OVOS hands the room audio to audio transformers. This one turns each bit of it into one number, how loud it was, and drops the audio. Nothing is recorded, kept or sent.
- What it keeps is how often the room has been how loud (one number per decibel) and the calibration, in a small JSON file in OVOS' data folder (`~/.local/share/mycroft/noise-level/noise-level.json`).
- It is only loaded when you name it in the listener's settings (see [Setup](#setup)).

## How it measures

- **As ears hear it.** The sound is A-weighted, as on a sound level meter, so a rumbling ventilator counts less than voices.
- **One number a second.** *Too loud* means over the limit for `hold` of the last `hold + 1` seconds, so a door that slams doesn't count, but voices with small breaks do.
- **Not itself.** It doesn't measure while the device speaks, records a question or plays something, nor for two seconds after.
- **Light.** The work is one small sum as the audio arrives: about 0.2 ms for each second of sound on a PC. No threads and no timers, so it also runs in a browser (Pyodide, as in Emkay).

## Are the decibels right?

A microphone doesn't know how loud its own numbers are. Until it is calibrated, the plugin takes the quietest it has heard for a quiet room (35 dB(A)) and counts from there. That is a guess, and `calibrated` is `false` in its answers; in a room that is never quiet it guesses too low.

Hold a sound level meter next to the device while the room sounds the same for half a minute, and send what it shows as `ovos.noise.calibrate` (or say it to Inside Voice). It is still no measuring instrument: don't use it to decide whether a noise is harmful.

## Setup

```bash
pip install ovos-audio-transformer-plugin-noise-level
```

Name it in `mycroft.conf` (that is the opt-in):

```json
{
  "listener": {
    "audio_transformers": {
      "ovos-audio-transformer-plugin-noise-level": {}
    }
  }
}
```

`"active": false` in the same place turns it off again. Its own settings go in the top-level `audio_transformers` section, under the same name:

| key | default | |
|---|---|---|
| `tail_seconds` | `2` | it waits this long after the device made a sound itself |
| `repeat_seconds` | `5` | while it stays too loud, `ovos.noise.loud` is sent again this often |

## On the bus

| message | |
|---|---|
| `ovos.noise.status` | how loud it is |
| `ovos.noise.watch` | `{"id": "my-skill", "limit_db": 62}` – tell me when it is louder than that. Optional: `hold` (seconds, 3) and `levels` (`true` for one `ovos.noise.level` a second) |
| `ovos.noise.unwatch` | `{"id": "my-skill"}` |
| `ovos.noise.calibrate` | `{"db": 55}` – what a sound level meter shows |
| `ovos.noise.forget` | forget the calibration and what the room sounds like |

Each answers with `<message>.response`:

```json
{"db": 52, "now_db": 49, "max_db": 67, "calibrated": false, "paused": false,
 "watching": [{"id": "my-skill", "limit_db": 62.0, "loud": false}]}
```

`db` is the middle one of the last 30 seconds, `now_db` the last and `max_db` the loudest of them.

A watch hears `ovos.noise.loud` when it gets too loud (and again every 5 seconds while it stays so) and `ovos.noise.calm` when it is over, each with `{"id", "db", "limit_db", "loud", "seconds"}`. When the listener starts, it sends `ovos.noise.ready`, and a skill that was watching asks again.

## Questions and ideas

Ask, share an idea or show what you made in [Plugins & Voices](https://github.com/orgs/emkay-voice/discussions/categories/plugins-voices) in Emkay's discussions – reading needs no account. Something that doesn't work goes in this repo's [issues](https://github.com/emkay-voice/ovos-audio-transformer-plugin-noise-level/issues).

## License

Apache-2.0. Made by [emkay-voice](https://github.com/emkay-voice), maintained by Andreas Lorensen.
