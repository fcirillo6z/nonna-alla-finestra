# Installation from scratch

From the cameras to the notification on your phone. You need a Linux computer with systemd (Ubuntu or Debian, Python 3.12
or later), a disk for the videos and the Home Assistant app on your phone. MediaMTX, Home Assistant and the service run
**on the same computer**: triggers are accepted only from there.

Camera names, for example `entrance`, use lowercase letters only and must be **the same in every file**.

## 1. Cameras
- A fixed IP address and a dedicated user, not the administrator.
- Main stream in H.264, for recording. Secondary stream enabled, if you want live video.
- Motion detection enabled, with its area. Keep the minimum alarm duration low ("Anti-Dither" on Dahua cameras, about
  10 s): as long as the alarm is on, new motion goes unnoticed.
- Synchronised clock.

## 2. Home Assistant
In Docker, using the host network (Home Assistant OS is not supported):

    docker run -d --name homeassistant --privileged --restart=unless-stopped --network=host \
      -e TZ=Europe/Rome -v /path/homeassistant:/config ghcr.io/home-assistant/home-assistant:stable

1. Open `http://ADDRESS:8123` and create your user.
2. Add the cameras in **Settings → Devices & services**, with the ONVIF integration or the one for your brand.
3. Walk in front of each camera and check that its motion sensor turns on and then off.
4. Log in from the app on your phone and allow notifications.

## 3. Files to prepare

    sudo apt install -y git ffmpeg curl python3-venv
    git clone https://github.com/fcirillo6z/nonna-alla-finestra.git
    cd nonna-alla-finestra
    cp install.env.example install.env
    cp config.example.json config.json
    cp zones.example.json zones.json
    cp mediamtx/mediamtx.example.yml mediamtx/mediamtx.yml
    cp homeassistant/nonna.example.yaml homeassistant/nonna.yaml
    chmod 600 mediamtx/mediamtx.yml

| File | What goes in it |
|---|---|
| `install.env` | folders, user, Home Assistant folder and container, Tailscale port |
| `mediamtx/mediamtx.yml` | for each camera: name, RTSP address of the main stream, video folder; the `_sd` entry with the secondary stream; network interfaces for the live view |
| `config.json` | camera names; `data` must match `DATA` in `install.env` |
| `zones.json` | valid areas; `{}` to use the whole image |

- **From your home network:** other devices can open the page only with `"listen": "0.0.0.0"` in `config.json`.
- **Disk space:** roughly 20 GB per day per camera. `recordDeleteAfter` sets how long recordings are kept.
- **Zones:** `tools/draw_zones.py`, see the README. You can add them later.

### The Home Assistant YAML
Edit it **here, in `homeassistant/nonna.yaml`**: `install.sh` copies it for you. Entity names are listed in
**Settings → Devices & services → Entities**.

| What to change | In the example |
|---|---|
| Motion sensor, one block per camera under `triggers` | `binary_sensor.entrance_motion_alarm` |
| `id` of the block: the camera name | `entrance` |
| Name shown in the notification, in `name` | `'entrance': 'Entrance'` |
| Cameras that notify only for people, in `filtered` | `['entrance']` |
| Phone | `notify.mobile_app_phone` |
| Tailscale address, in `image` and `clickAction` | `https://NAME.TAILNET.ts.net:8443/` |
| Live image, in `image`, if your entity is not called `camera.NAME_main` | `camera.entrance_main` |
| Sensor watched in case it stays on, twice in the last automation | `binary_sensor.entrance_motion_alarm` |

If the sensor name contains `human`, the alert is already treated as a person.

### Live video (optional)
To be notified within a few seconds create `secrets.json`, with permissions 600, using the **secondary** stream:

    {"live": {"entrance": "rtsp://USER:PASSWORD@ADDRESS:554/cam/realmonitor?channel=1&subtype=1"}}

This is the path for Dahua cameras: other brands use a different one.

## 4. MediaMTX
1. Download the package for your CPU from the [official releases](https://github.com/bluenviron/mediamtx/releases)
   (`linux_arm64` or `linux_amd64`) and extract the `mediamtx` file into the `mediamtx/` folder.
2. Create the video folder set in `MEDIAMTX_VIDEO`, writable by the user set in `RUN_USER`.
3. Install it and check that files appear in the video folder:

       sudo bash mediamtx/install.sh
       journalctl -u mediamtx -n 20

To change the configuration later, edit `mediamtx.yml` and run it again. Recording stops for a few seconds.

If it prints `NOT CONNECTED`, check that camera's address, user and password in `mediamtx.yml`.

## 5. Tailscale (optional)
Needed to open events and photos from the notifications, even away from home, without exposing anything to the Internet.
Install Tailscale on the computer and on the phone with the same account, then set `TAILSCALE_PORT="8443"` in
`install.env`. `tailscale status --peers=false --json | grep DNSName` shows the name to use in the YAML.

## 6. The service

    sudo bash install.sh

It downloads the model, creates the service, copies the YAML into the Home Assistant `packages/` folder and validates it. It
also adds this to `configuration.yaml`, after saving a copy:

    homeassistant:
      packages: !include_dir_named packages

If `HA_CONFIG` is empty you have to do these two things by hand. At the end it prints the address of the page.

- **The first time, restart Home Assistant.**
- **After any change** run `install.sh` again; if you changed the YAML, press
  **Settings → Tools → YAML → All YAML configuration**. In older versions "Tools" is called "Developer tools".

## 7. Test
1. Walk in front of a camera: the notification should arrive.
2. Tap it: the event should open, with photo and video.
3. To have the page inside Home Assistant, add a dashboard of type "Webpage".

| If it does not work | Check |
|---|---|
| No event on the page | does the sensor turn on in Home Assistant? did the automation run? |
| The event is "Not verified" | is MediaMTX recording? is the camera name the same everywhere? |
| The event is there but no notification | is the outcome "Person"? is the camera muted? |
| The notification has no photo or does not open the event | is Tailscale running on the phone? |
| The live view stays black | are you at home or on Tailscale? does a firewall block UDP port 8189? does the camera send H.264? |
| Anything else | `journalctl -u nonna -n 50` |

Everything starts again on its own after a reboot. To stop the service:
`sudo systemctl disable --now nonna`. The data is kept.
