# 🐱 VRS Cat

A little cat sleeps in the corner of your desktop. When your bus is coming, it wakes up
and tells you, a few minutes early, so you have time to pack up and walk to the stop.

![The cat sleeping, showing the next buses, and waking up for a bus](docs/screenshot.png)

- Live departures with real-time delays, for every stop in the VRS area (Köln, Bonn,
  Rhein-Sieg, …) and the rest of NRW.
- You choose your stop, your destination and how many minutes before the bus to wake you.
- Active hours: it only wakes you when you want (for example 16:00 to 19:00), not when you
  arrive at the office in the morning.
- Works on Windows, macOS and Linux.

## Download and run

Get the file for your system from the
[latest release](https://github.com/sagwl96/vrs-cat/releases/latest):

| System | File | First start |
|---|---|---|
| Windows | `vrs-cat-windows.exe` | Double-click it. If Windows shows "Windows protected your PC", click **More info → Run anyway** (the app is not signed). |
| macOS (Apple Silicon) | `vrs-cat-macos.zip` | Unzip, move **VRS Cat** to Applications, then **right-click → Open → Open** (the app is not notarized). |
| Linux | `vrs-cat-linux` | `chmod +x vrs-cat-linux && ./vrs-cat-linux`. On Debian/Ubuntu you may need `sudo apt install libxcb-cursor0`. |

Or run it from source on any system with [uv](https://docs.astral.sh/uv/):

```bash
uv run vrs_cat.py
```

## How to use it

![Settings window](docs/settings.png)

1. **Right-click the cat** (or its tray icon) → **Settings…**
2. Start to type your stop and pick it from the list that appears. Umlauts and exact spelling do not
   matter: `koln neum` finds Köln Neumarkt and `siegbrg` finds Siegburg Bf. Do the same for the
   destination. If a stop is not in the list, press **Enter** to search online.
3. Set **Wake me … min before**.
4. Set **Only between … to …**, for example 16:00 to 19:00. Outside these hours the cat only
   sleeps: no alerts and no server requests. Use the same time twice (for example 00:00 to 00:00)
   for all day. A window like 22:00 to 02:00 goes past midnight.
5. Click **OK**.

| You do | The cat does |
|---|---|
| Nothing | It sleeps 💤 |
| Your bus is due | It wakes up, says which bus leaves in how many minutes, and sends a notification |
| Click it during an alert | "Have a good trip!", then it sleeps again |
| Click it at other times | It shows the next 3 buses (outside active hours it also says "Off duty") |
| Drag it | It moves (and remembers where) |
| Right-click it | Menu: next buses, settings, quit |

Settings are saved in `~/.config/vrs-cat.json`.

To start it automatically when you log in, add the file to your system's startup apps
(Windows: put a shortcut in `shell:startup`; macOS: System Settings → General → Login Items;
Linux: your desktop's "Startup Applications").

## Where the data comes from

The cat asks the public timetable server `efa.vrr.de` (EFA), which covers all of NRW
including the VRS area, once a minute. No account or API key is needed.

The stop suggestions come from `assets/stops.tsv`, made from the
[VRS open data](https://www.vrs.de/fuer-unternehmen/open-data-service) (Data licence Germany – Zero 2.0).
To update it, download the GTFS file there and run `python3 tools/build_stops.py google_transit_goR.zip`.

VRS also has an [official API](https://www.vrs.de/fuer-unternehmen/open-data-service),
but you must request access by email and sign an agreement first.

This is an unofficial hobby project. It is **not** made by or affiliated with VRS, VRR or
go.Rheinland. Departure times may be wrong; check the official timetable when it matters.

## Cat pictures

The cat photos in `assets/` are AI-generated (Qwen-Image) with the background removed (BiRefNet).
They are released under the same MIT license as the code.

## Check

```bash
python3 vrs_cat.py --selftest
```

## License

MIT
