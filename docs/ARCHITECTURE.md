# How it works

## From motion to notification
1. The camera reports motion or a person; Home Assistant calls `POST /api/trigger`.
2. The service creates the event right away and answers with its ID: the notification is sent without waiting.
   For the cameras listed in `filtered` it answers when it has a result, and the notification is sent only for a person.
3. In the background it asks MediaMTX for 3 s windows, from 1 s before to about 17 s after, and analyses one frame per
   second. It stops at the first window containing a person.
4. It stores the outcome, the best photo and the bounding box. The video is cut only when you open it.

## Live video
For the cameras in `secrets.json` the secondary stream is watched first, at about two images per second:
1. Motion opens the stream. It is watched until `live_seconds` have passed since the last trigger, 100 s at most.
2. If a person shows up the answer is immediate; the photo is later replaced with the sharper one from the recording.
   The stream stays open for `live_linger`: a trigger in that period does not have to wait for it to open.
3. If nobody shows up the recording is checked as well. A new trigger interrupts that check and goes back to the live
   stream, so whoever arrives right after a change of light does not have to wait.

If the live stream does not open or breaks, only the recording is used. There is no pause here after finding nobody.
The main stream is not suitable: with one full image every 8 s, it takes just as long to open.

## Live view
The browser sends a WebRTC offer to `/api/live`; the service checks access and passes it to MediaMTX, which listens on
`127.0.0.1` only. The encrypted video then goes straight from MediaMTX to the browser on UDP port 8189, at home or through
Tailscale. Nothing is re-encoded, and leaving the page closes the streams.

When switching to HD, SD stays on screen until the first full image arrives. That can take as long as the camera's
I-frame interval (8 s on some cameras): lowering it makes HD open faster, but recordings take more space.

## Previews of the recordings
A 320x180 image per minute lets you browse the day without opening videos: about 50 MB per day with four cameras. Missing
minutes, such as those before the installation, are created only on request, from **Options** on the home page. Previews
are deleted together with their recordings. Someone passing for a few seconds may not appear: for that there are the event
marks. `"previews": false` in `config.json` turns them off.

Previews are written every minute. To spare an SSD, `bulk_data` in `config.json` puts them, together with the videos
prepared for viewing, on another disk: `install.sh` moves the existing ones. Events, their photos and the kept videos stay
in `data`. If that folder cannot be written, at startup or later, Nonna logs the error and stops, without switching to
another folder: systemd tries again every 10 seconds. Until then events are not recorded.

MediaMTX walks through a recording from the beginning at every request. If `recordings` in `config.json` lists the
folders, `recordings.py` reads only the parts needed, and one ffmpeg makes the images of all cameras. With four cameras on
an Odroid HC4 a minute costs 1.4 s of CPU instead of 3 to 8. The user of the service must be able to read those folders,
and `recordPath` must end as in `mediamtx.example.yml`. If a file cannot be read, MediaMTX is used.

## Why it is done this way
- **Recordings and streams, not snapshots:** the camera used for testing refreshes its snapshot only every 4 s.
- **Full decoding:** keyframes alone (as rare as one every 8 s) would miss people passing quickly.
- **No grey bars:** YOLOX expects a square image, and with 16:9 video almost half of it would be grey. The model header is
  changed in memory to accept any height: on an Odroid HC4 one image takes 0.36 s instead of 0.58. People touching
  the bottom edge score lower this way, so a person between 0.40 and the threshold is checked again on the square image.
  A model that cannot be changed is used with its own size.
- **15 seconds:** with 5 s, people entering the frame late were not seen.
- **0.70 threshold:** in our tests false positives reached 0.64. Real people scored 0.78 or more by day, but as low as
  0.71 at night under infrared light.
- **Feet inside the zone:** excludes people on the street even when their body overlaps the area.

## Debounce, per camera
| Situation | New triggers |
|---|---|
| Analysis running, within 9 s of the first trigger | merged into the event (`repeats`): that stretch is already being checked |
| Analysis running, later than that | queued; merged into the event if a person is found meanwhile |
| Live video open | merged, and the stream is watched for longer |
| After a person, or with recognition off | merged for 60 s |
| After finding nobody | queued for 10 s, then 20, 40, 60; reset after 10 quiet minutes |

The queue becomes a new event and is checked on the recording, around each trigger: whoever arrives right after a false
alarm is not lost. At most 4 triggers are queued, the first one and the three most recent.

**Sensor stuck on:** if the camera's "motion ended" message gets lost, the sensor in Home Assistant stays on and the next
motion triggers nothing. A second automation checks every 3 seconds whether the camera has repeated the signal, and in
that case starts the analysis anyway.

Recordings of different cameras are analysed one at a time.

## Settings (`config.json`)
| Name | |
|---|---|
| `listen`, `port` | listening address and port |
| `data` | data folder, same as `DATA` in `install.env` |
| `mediamtx` | address of the MediaMTX playback server |
| `mediamtx_webrtc` | address of the MediaMTX WebRTC server; without it there is no live view |
| `cameras` | cameras: name and label |
| `recognition` | recognition, `true` or `false` per camera; on if missing |
| `person_threshold`, `animal_threshold` | minimum confidence for people and animals, from 0 to 1 |
| `seconds_before`, `seconds_after` | seconds analysed before and after the trigger |
| `pause_after_person`, `pause_after_nobody`, `max_pause` | debounce: pause after a person, after nobody, and its maximum, in seconds |
| `live_seconds`, `live_linger` | how long the live video stays open: 20 and 180 if missing |
| `video_before`, `video_after` | seconds of event video before and after |
| `event_days`, `photo_days_without_person` | days to keep events, and photos without a person |
| `bulk_data` | folder for previews and prepared videos, written often and easy to make again: put it on a hard disk to spare an SSD; `data` if missing |
| `previews` | `false` turns off the preview image per minute; on if missing |
| `recordings` | camera and folder of its recordings, to make previews with less work; optional |
| `model_colors` | `rgb` (OpenCV Zoo) or `bgr` (original YOLOX) |
| `threads` | CPU threads for the model |
| `tailscale_users` | who can enter without a key; filled in by `install.sh` |

## Access
From the network you need the key; through Tailscale it is enough to be the owner. `/api/trigger` accepts only programs
on the same computer. MediaMTX listens on `127.0.0.1` only, except for UDP port 8189,
which carries the live video and works only for sessions opened through the service.

## Maintenance
Edit, test, install, then publish:

    python3 -m unittest discover -s tests
    sudo bash install.sh
    git add -A && git commit -m "Description" && git push

- **First time, in every clone:** `git config core.hooksPath .githooks` enables the hook that blocks secrets.
- **Private words:** list them in `.local-secrets`, one per line (names, surnames, hosts). It is never published.
- **Your real settings** (`config.json`, `zones.json`, `install.env`, `secrets.json`, the `.yaml` and `.yml` files
  without `.example`) are not in git, so back them up separately.
- **Logs:** `journalctl -u nonna`
- **Changing the model:** `MODEL` in `install.env`, see the README.
- **onnxruntime:** at every upgrade check that `ORT_DISABLE_TELEMETRY` still works.
