# Nonna alla finestra

*"Grandma at the window": she looks outside all day, remembers who walked by, and never mistakes a cat for a person.*

Filters motion alerts from your cameras and keeps a browsable history, on small hardware and without any cloud.
Tested on an Odroid HC4 (4 Cortex-A55 cores, 4 GB of RAM).

    camera ──motion──▶ Home Assistant ──trigger──▶ nonna.py ──▶ history (SQLite, photos)
       └─────RTSP─────▶ MediaMTX ──recordings─────────┘   └──▶ web page and JSON API

- **Person filter** based on YOLOX-S int8: about 0.6 s per image with 2 threads on the Odroid HC4.
- **Works on recordings**: it can look back in time, and a busy moment does not make it lose events.
- **Live video**, optional and opened only when something moves, to alert you within a few seconds.
- **Can be turned off** per camera: the event is still stored, just not analysed.
- **Zones**: a person counts only if their feet are inside the area you drew.
- **Debounce** per camera, with growing pauses when the motion is only noise.
- **One analysis at a time**, at low priority. No CPU usage when idle.
- **Mute** a camera's notifications for some hours or days.
- **Live view** of all cameras, with a choice between low and full resolution.
- **Continuous recordings** in their own tab, with a timeline to slide your finger on, a preview image
  per minute and the events marked on it.
- **Video on demand**: no clips are stored, they are cut from the MediaMTX recordings when you open an event.

## Requirements
Linux with systemd, Python 3.12 or later, ffmpeg, MediaMTX with `playback: true` and recording enabled,
Home Assistant on the same computer.

## Installation
**Full guide, including cameras and Home Assistant: [docs/INSTALLATION.md](docs/INSTALLATION.md).**

In short, if you already run MediaMTX and Home Assistant: copy the `.example` files removing "example" from
their names, adapt them and run `sudo bash install.sh`.

**Zones:** `tools/draw_zones.py zone.html entrance=photo.jpg` creates a page where you can draw them.
A camera without zones uses the whole image.

**Recognition:** turn it off per camera in `config.json`, then run `install.sh` again:

    "recognition": {"garden": true, "entrance": false}

With `false` the event is stored with photo and video, and every alert from the camera is trusted. This is useful if the
camera is already good at detecting people, or if the CPU is weak. If it is off everywhere, the model is not even loaded.

**Model:** it is not in this repository. `install.sh` downloads the official one (9 MB) and verifies its checksum.
To use another one, set its path or https address in `install.env`:

    MODEL="/path/my_model.onnx"
    MODEL_SHA256="checksum of the file"

It must be a YOLOX exported to ONNX with raw output and COCO class numbering (0 = person). If the format is wrong the
installation stops and the previous model stays in use. Models from the original YOLOX project need
`"model_colors": "bgr"` in `config.json`. With a different model, `person_threshold` has to be tuned again.

**Live video (optional):** without it, a filtered notification arrives after about 8 s, because the recording has to be
written first. To bring that down to a few seconds, create `secrets.json` (never committed) with the *secondary*,
low resolution stream of the cameras you want:

    {"live": {"entrance": "rtsp://USER:PASSWORD@ADDRESS:554/path"}}

The stream opens when something moves and stays open for 20 s after the last trigger, or 3 minutes after a person.
Then it closes.

**Filtered notifications:** in the Home Assistant automation, `filtered` lists the cameras that notify you only when the
service sees a person. If the service does not answer or cannot check, the notification is sent anyway. The other
cameras notify immediately.

**Live view:** the "Live" tab shows all cameras; tap one to enlarge it and switch between SD and HD. Double tap for full
screen, then pinch, use the wheel or double tap to zoom. MediaMTX sends the
video to the browser over WebRTC without re-encoding it, so the cameras must send H.264. HD is the stream being recorded,
SD is the `CAMERA_sd` path in `mediamtx.yml` and opens only while someone is watching. It has no sound. To turn it off,
remove `mediamtx_webrtc` from `config.json` and set `webrtc: false` in `mediamtx.yml`.

**Mute:** the "Mute" button on the events page, or on a single event, stops the notifications of a camera for hours
or days (30 at most). They then come back on their own. Events are still stored.

## API
Send the key (the `key` file in the data folder) as `Authorization: Bearer …`, except from the same computer. With
`"listen": "127.0.0.1"` the service cannot be reached from the network.

| Method | Path | |
|---|---|---|
| GET | `/api/events?camera=&outcome=&from=&to=&limit=` | list of events by camera, outcome, from, to, limit; ISO 8601 dates |
| GET | `/api/events/ID` | one event |
| GET | `/api/summary?day=YYYY-MM-DD` | totals of the day |
| GET | `/api/recordings?camera=&day=` | recorded intervals of the day, and the minutes with a preview |
| GET, POST | `/api/previews` | progress of the past previews; `{"hours":24}` creates them (0: all), `{"stop":true}` stops |
| GET | `/preview/<camera>-<time>.jpg` | preview of a minute (Unix time) |
| GET | `/recording/CAMERA-START-DURATION.mp4` | continuous recording: start in Unix seconds, 30 s at most |
| GET | `/photo/ID.jpg`, `/video/ID.mp4?shift=30` | photo and video, shifted by `shift` seconds |
| POST | `/api/events/ID/verdict` | your verdict: `{"value": "right"}` or `"wrong"` |
| POST | `/api/events/ID/keep` | keep the video forever |
| GET | `/api/mutes` | muted cameras and until when |
| POST | `/api/mute` | mute: `{"camera": "entrance", "hours": 4}`, hours from 0 (unmute) to 720 |
| POST | `/api/live` | live view: `{"camera", "quality": "sd" or "hd", "sdp"}` with a WebRTC offer; returns the answer |
| POST | `/api/trigger` | trigger, same computer only: `{"camera", "kind", "when", "wait"}`. With `wait` it answers when the analysis is over, and `notify` tells whether to notify |

| Outcome | |
|---|---|
| `person`, `cat`, `dog`, `bird` | what was recognised |
| `nobody` | just motion |
| `not_analyzed` | recognition is off |
| `not_verified` | the check failed: treat it as a possible alarm |
| `analyzing` | analysis in progress |

## Access through Tailscale
With `TAILSCALE_PORT=8443` in `install.env` the history is available over HTTPS, only from your own Tailscale devices
and without a key. It is not exposed to the Internet. You can add its address to Home Assistant as a "Webpage" dashboard.

## Limitations
- The model makes mistakes, especially with people who are far away or partly hidden: this is not an alarm system.
- The key travels over HTTP: outside your home network use a VPN or an HTTPS proxy.
- Filming other people or public areas may be subject to privacy laws.

## Privacy
The official onnxruntime builds send usage data to Microsoft by default. Here telemetry is disabled with
`ORT_DISABLE_TELEMETRY=1`, both in the code and in the service.

## Layout
| Path | |
|---|---|
| `nonna.py` | the service: debounce, analysis, history, API, video |
| `detector.py` | detector |
| `recordings.py` | reads recordings from any point, for the previews |
| `page.html` | web page (events, recordings, live, single event) |
| `homeassistant/` | triggers and notifications |
| `mediamtx/` | continuous recording |
| `tools/draw_zones.py` | zone drawing tool |
| `tests/` | automated tests |
| `docs/INSTALLATION.md` | installation from scratch |
| `docs/ARCHITECTURE.md` | how it works, thresholds, settings, maintenance |

## License
The code is released under the MIT license, see `LICENSE`.

## Third-party licenses
The default model, downloaded by `install.sh`, is YOLOX-S (Copyright 2021-2022 Megvii Inc.) in the int8 version from
[OpenCV Zoo](https://github.com/opencv/opencv_zoo), under the Apache 2.0 license: see `licenses/YOLOX-Apache-2.0.txt`.
SHA-256 `01a3b0f400b30bc1e45230e991b2e499ab42622485a330021947333fbaf03935`.

---

*A Nonna Anna, che dalla finestra non si perdeva nessuno e con tutti scambiava due parole.*

*To Nonna Anna, who never missed anyone from her window, and had a few words for everybody.*
