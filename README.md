# Custom Ulanzi D200 Stream Deck + Philips Hue Integration

![Ulanzi D200 Stream Deck Device](assets/device.jpg)

This project is a highly customizable, local Python-based controller for the **Ulanzi D200 Stream Controller**, integrating directly with your local **Philips Hue REST API**. It allows the physical tactile LCD keys of the D200 to:
1.  Toggle Philips Hue lights and smart plugs.
2.  Adjust light brightness.
3.  Display real-time states ("ON", "OFF", brightness %) dynamically drawn over custom PNG icons with solid color status backgrounds.
4.  Render a background digital clock widget ("HH:MM") updating in real time based on customizable timezone configuration.
5.  Render real-time geometric Weather widgets (for Today and Tomorrow) with caching and tap-to-force-refresh, plus wide weather panels (4-day forecast or 3-hour temperature/rain graph) on the info screen.
6.  Display Windows PC telemetry statistics (CPU, GPU, RAM, and Disk) with smooth 5-second slide carousel rotations.
7.  Show Tasmota MQTT sensors (temperature, humidity) and power consumption.
8.  Show airplanes and helicopters flying near home (free [adsb.fi](https://adsb.fi) ADS-B API).
9.  Show USD / EUR / BTC quotes in BRL with daily variation arrows (free [AwesomeAPI](https://docs.awesomeapi.com.br/api-de-moedas), no key).
10. Show up to 4 MQTT temperature sensors on a single key (2x2 grid) with warming/cooling arrows and OFFLINE detection.
11. Time widgets: five progress bars (hour, day, week, month, year), concentric progress rings, and a clock with weekday and date.
12. Show upcoming Google Calendar events on a key (alternating when there are several), with countdown (yellow under 1 h, red when about to start; green background while in progress) and each calendar's color; tomorrow's events say "amanhã" in cyan.

For developers and off-grid testing, the application includes a robust **Simulator Mode** that allows you to emulate button clicks from your console and writes visual screens directly to a local directory for preview.

---

## 🖼️ Widget Gallery

Images rendered by the app itself in Simulator Mode (sample data).

**Buttons** (left to right): current weather, today's forecast, tomorrow's forecast, PC monitor, GPU monitor, Tasmota temperature/humidity sensor, Tasmota power.

![Button widgets](assets/widgets/buttons.png)

**Wide info screen** (`index: 13`): `weather_panel` and `weather_graph`.

![Weather panel](assets/widgets/weather_panel.png)

![Weather graph](assets/widgets/weather_graph.png)

**Flight radar** (`flight_radar`): clear sky, then two screens per flight (LATAM, GOL, a helicopter), and an emergency squawk.

![Flight radar](assets/widgets/flight_radar.png)

**Sensor grid, currency rates and time widgets** (left to right): `tasmota_sensors`, `currency_rates`, `time_bars`, `time_progress`, `clock_date`.

![Sensor grid, rates and time widgets](assets/widgets/new_widgets.png)

**Google Calendar** (`calendar`): hours countdown and a tomorrow event (two pages of the rotation), under 1 h, about to start, in progress, and no events.

![Google Calendar widget](assets/widgets/calendar.png)

---

### 📅 Calendar widget (`action_type: calendar`)

1. In Google Calendar, open **Settings → your calendar → Integrate calendar** and copy the **Secret address in iCal format**.
2. Add it to `server/.env` as `GOOGLE_CALENDAR_ICS_URL=...` (separate several calendars with commas). The address works as a password: keep it out of `config.yaml` and git.
3. Run `pip install -r requirements.txt` and restart the service.

Each page shows the event name, start time and countdown (minutes under 1 h, whole hours up to 6 h, none further away; tomorrow's events say "amanhã" until 1 h before). The key alternates between up to 3 timed events of today and tomorrow every 5 s (`max_events`, `rotate_seconds`; those already over are left out), downloads every 5 minutes (`poll_interval`), turns the countdown red 15 minutes before an event (`soon_minutes`) and shows OFFLINE after 30 minutes without a successful download (`offline_minutes`); all-day and cancelled events are ignored. Tap it to refresh. In `config.yaml`, `calendars: [{name, color}]` (same order as the links) sets the short name and color shown at the top.

---

## 💡 Motivation & Purpose

The primary goal of this project is to connect the **Ulanzi D200 Stream Controller** directly to a **dedicated Linux server** as a standalone home automation and telemetry hub.

By running the controller on a dedicated server rather than a primary workstation (PC or Mac):
* **Centralized Operation:** Home appliances, lights, and smart plugs are managed 24/7 without requiring a personal desktop or laptop to remain powered on.
* **Autonomous Controller:** The Stream Deck operates independently as an always-on physical smart control panel and desk widget.
* **Future Remote Control:** It lays the groundwork to remotely power on, monitor, and execute commands on both Windows PC and Mac workstations from a single, centralized Linux server hub.

## 📂 Repository Structure

The project is split into specialized subdirectories to keep server logic cleanly decoupled from clients:
*   `server/`: Contains all server-side python services, configurations, verification test suites, and virtual environments running on the Linux host.
*   `clients/windows/`: Contains Windows-side telemetry scripts (kept for historical client-push compatibility).
*   `tasks/`: Checklists, lessons learned, and design artifacts.

---

## 🛠️ Setup Instructions (Linux Server)

### 1. Environment and Packages
This project is built using Python 3.9+. Navigate to the `server/` subdirectory to configure your local virtual environment:

```bash
# Navigate to the server folder
cd server

# Initialize virtual environment
python3.9 -m venv venv

# Activate virtual environment
source venv/bin/activate

# Install requirements
pip install -r requirements.txt
```

Widget text is drawn with Liberation Sans Bold, which reads well on the small keys. Without it the app falls back to the Pillow built-in font and drops the accents:

```bash
sudo apt install fonts-liberation
```

---

### 2. Philips Hue Bridge Configuration
To control your lights, you need to configure the local network bridge connection.

1.  **Find your Hue Bridge IP Address:** You can find it on your router's client list or via `https://discovery.meethue.com`.
2.  **Generate a Developer Username (API Key):**
    *   Press the physical link button in the center of your **Hue Bridge**.
    *   Within 30 seconds, run the following `curl` command in your terminal, replacing `<BRIDGE_IP>` with your bridge's IP:
    ```bash
    curl -X POST -H "Content-Type: application/json" \
         -d '{"devicetype":"ulanzi_streamdeck#linux"}' \
         http://<BRIDGE_IP>/api
    ```
    *   The bridge will return a JSON response containing a generated `username` string (this is your API Key). Keep this private.

### 3. Environment Secrets (.env) & Weather Location

Create a `.env` file inside the `server/` directory by copying the example template:

```bash
cd server
cp .env.example .env
```

Edit the `server/.env` file and configure your credentials:
```env
HUE_BRIDGE_IP=192.168.1.100
HUE_USERNAME=your_generated_api_username
SIMULATOR_MODE=True            # Set to False to communicate with physical D200 hardware
TIMEZONE=America/Sao_Paulo    # Configure your preferred local timezone

# Weather location (Open-Meteo, no API key needed)
WEATHER_CITY=Sao Paulo,BR
# WEATHER_LATITUDE=-23.5505   # optional coordinates; default is the flight radar home
# WEATHER_LONGITUDE=-46.6333
```

The weather location is `WEATHER_LATITUDE`/`WEATHER_LONGITUDE` if set, otherwise the flight radar home (`FLIGHT_RADAR_LATITUDE`/`FLIGHT_RADAR_LONGITUDE`), otherwise `WEATHER_CITY` looked up by name. Coordinates are rounded to ~1 km before being sent to Open-Meteo.

Weather data comes from [Open-Meteo](https://open-meteo.com/), which is free and needs no account or API key.

---

## 🌙 Smart Screen Auto-Sleep & Display Awake Overrides

The Stream Deck includes an intelligent, power-saving screen management engine that balances display longevity with 24/7 accessibility.

### 1. How Auto-Sleep Works
Screen backlight sleep can be triggered in two ways:
* **Scheduled Sleep Window (`screen_sleep_start` & `screen_sleep_end`)**: Automatically dims the screen backlight to `0%` during your specified night hours (e.g. `"23:59"` to `"07:00"`).
* **Inactivity Timeout (`screen_sleep_timeout`)**: Turns off the screen backlight after a specified period of no physical key presses (default: `300` seconds / 5 minutes). Set to `0` to disable inactivity sleep completely.

### 2. Touch-to-Wake Gesture Interception
When the screen is sleeping (`0%` backlight), touching **any physical key** on the Stream Deck immediately wakes up the display to `80%` brightness. 

*To prevent accidental toggles at night*, the initial keypress that wakes up the screen is **intercepted and discarded**—it will not trigger light toggles or actions. Subsequent presses will execute actions normally.

### 3. Smart Display Awake Overrides (`config.yaml`)
You can configure smart conditions to keep the Stream Deck screen **awake and fully lit** even during scheduled sleep hours or inactivity timeouts:

```yaml
# 1. Scheduled Night Sleep Window (set to "" to disable)
screen_sleep_start: "23:59"
screen_sleep_end: "07:00"

# 2. Inactivity Sleep Timeout in seconds (set to 0 to disable)
screen_sleep_timeout: 300

# 3. PC Monitor Override: Keep screen awake while target PC IP is ONLINE & transmitting telemetry
keep_screen_on_pc_monitor: "192.168.31.101"   # Supports single IP, "localhost", or comma-separated list "192.168.31.101, localhost"

# 4. Philips Hue Light/Plug Override: Keep screen awake while ANY of the listed device IDs are turned ON
keep_screen_on_hue_ids: "2, 5, 6"             # Comma-separated list of Hue Light/Plug IDs
```

#### How the Overrides Work:
- **Active PC Gaming / Workstation**: While your PC (`192.168.31.101`) is powered on and sending telemetry data (via LibreHardwareMonitor), the Stream Deck detects active telemetry and prevents the screen from going to sleep.
- **Active Room Lighting**: While any of your selected Philips Hue devices (e.g. Desk Lamp `2` or Monitor Plug `6`) are turned `ON`, the Stream Deck assumes you are in the room and keeps the display illuminated.
- **Automatic Resume**: As soon as the PC is shut down and all specified lights are turned `OFF`, the Stream Deck automatically resumes its sleep schedule. Waking the screen this way does not restart the inactivity timer (only key presses do), so if you have been idle for longer than `screen_sleep_timeout` during the sleep window, the screen goes off again right away. The PC counts as offline after 30 seconds without telemetry.

---

## 👆 USB Reconnect, Info Screen Background, Button Debounce & Long Press (Lights / Plugs)

- **USB auto-reconnect**: if the D200 is unplugged (or missing at startup), the service stays running, sleeps `hardware_reconnect_seconds` (default `10`) between attempts instead of looping, and resumes by itself once the device is back, re-sending the button page.
- **Info screen background**: the D200 draws the Ulanzi logo behind the clock/stats. `small_window_background` replaces it by uploading an image for the wide screen cell: `""` (default) = solid black, `"default"` = keep the factory logo, or a path to your own image (fit to 458x196).
- **Debounce**: `button_debounce_seconds` (default `0.35`) drops rapid repeated presses of the same button (contact bounce / double clicks).
- **Long press**: buttons with `device_type: "light"` or `"plug"` and `action_type: "hue_toggle"` accept `long_press_off_seconds` and/or `long_press_on_seconds`. Holding the button for that long explicitly turns the device OFF / ON, firing as soon as the time is reached (no need to release).
- **Protected direction**: a short press never performs a direction that has a long press configured. For example, with `long_press_off_seconds` set, a tap only turns the device ON and it must be held to turn it OFF, which avoids accidentally switching off a 3D printer mid-print. If both are set, short presses do nothing (use different times for each).

```yaml
  - index: 4
    device_type: "plug"
    action_type: "hue_toggle"
    target: "7"
    label: "Impressora 3D"
    long_press_off_seconds: 2   # hold 2s to turn OFF; a tap only turns ON
```

---

## ☀️ Weather Widgets & Temperature Color Gradients

Weather data comes from the free [Open-Meteo](https://open-meteo.com/) API (no API key). The Stream Deck features real-time weather widgets for current conditions (`action_type: weather`), today's forecast (`action_type: weather_forecast`), and tomorrow's forecast (`action_type: weather_forecast+1`).

### Wide Weather Panel (`action_type: weather_panel`)
The D200 info screen can be used as a wide display instead of the clock. Add a button with `index: 13` and `action_type: weather_panel` (`small_window_mode` is forced to `2`, background only). It shows the current temperature, rain chance and today's min/max on the left, and the next 4 days on the right (weekday, icon, max and min, rain chance when ≥ 30%). Temperatures follow the color scale below and icons are colored by condition (yellow sun, white clouds, blue-gray rain, etc.). It is only redrawn and re-uploaded when the data changes.

![Weather panel](assets/widgets/weather_panel.png)

### Wide Weather Graph (`action_type: weather_graph`)
Alternative to `weather_panel` on the info screen (`index: 13`). The left block (current conditions) is identical; the right side shows one bar per 3-hour forecast (next ~4 days). Bar height is the temperature on a 0–40 °C scale and bar color follows the temperature color scale. A dotted white line marks each midnight, with the weekday written above each day. A translucent white curve over the bars shows the forecast rain in mm per 3 hours (0 to 30 mm, `WEATHER_GRAPH_MAX_RAIN_MM` in `deck_manager.py`). No numbers are drawn.

![Weather graph](assets/widgets/weather_graph.png)

### 1. Dynamic Temperature Gradient Backgrounds
When displaying weather forecasts, the button background dynamically interpolates a horizontal color gradient derived from the predicted **Minimum** (left) and **Maximum** (right) temperatures:

- **$\le$ 0°C**: Crisp Pure White (`#FFFFFF`)
- **10°C**: Electric Cyan (`#00FFFF`)
- **24°C**: Deep Oceanic Blue (`#0000FF`)
- **30°C**: Sunset Amber Orange (`#FFA500`)
- **$\ge$ 50°C**: Intense Crimson Red (`#FF0000`)

*Example:* A forecast predicting `17°C` to `30°C` generates a continuous smooth gradient transitioning from Deep Blue on the left to Vibrant Orange on the right, overlaid with a translucent dark container for high-contrast legibility.

### 2. Geometric Weather Icons
Weather conditions map directly to clean geometric vector drawings (white on the weather buttons, colored by condition on the wide panel):
* **`clear`**: Sun outline with 8 radiating solar rays.
* **`clouds`**: Fluffy cloud silhouette.
* **`rain`**: Cloud silhouette with falling diagonal raindrops.
* **`thunderstorm`**: Cloud silhouette with a center lightning bolt.
* **`snow`**: Cloud silhouette with delicate snowflake crosses.
* **`mist`**: Layered horizontal fog/breeze lines.

---

## 🌡️ Sensor Grid, 💱 Currency Rates & 🕒 Time Widgets

### Multi-sensor grid (`action_type: tasmota_sensors`)
Up to 4 MQTT temperature sensors (temperature + humidity) on one key, in a 2x2 grid. Temperatures use the color scale below; an orange ▲ / blue ▼ shows whether a room is warming or cooling compared with the previous reading (steady = no arrow).

```yaml
- index: 9
  device_type: "widget"
  action_type: "tasmota_sensors"
  label: "Casa"
  offline_minutes: 80        # no report for longer than this -> OFFLINE (many sensors report only hourly)
  sensors:
    - {label: "Sala",   topic: "tele/Sala/SENSOR"}
    - {label: "Quarto", topic: "tele/Quarto/SENSOR"}
```

Last readings and a 6 h history are stored in `server/.cache/mqtt_state.json`, so hourly sensors keep showing their value after a service restart. MQTT topics are case-sensitive.

### Currency rates (`action_type: currency_rates`)
Up to 3 quotes from the free [AwesomeAPI](https://docs.awesomeapi.com.br/api-de-moedas) (no key): price, daily variation and a green ▲ / red ▼ arrow. Polling is skipped while the screen is off; a tap refreshes right away. After `offline_minutes` (default 15) without a successful query the key shows `OFFLINE` with dimmed values; the last quotes are kept in `server/.cache/rates_state.json`.

```yaml
- index: 11
  device_type: "widget"
  action_type: "currency_rates"
  label: "Cotação"
  pairs: ["USD-BRL", "EUR-BRL", "BTC-BRL"]   # "BASE-QUOTE", up to 3
  poll_interval: 60
  offline_minutes: 15
```

### Time widgets
All use the `TIMEZONE` from `.env` and are redrawn once a minute.

* `time_bars`: five bars filling from the bottom, labeled with what a full bar means: **H** (the minutes fill an hour), **D** (the hours fill a day), **S** (the days fill a week), **M** (the days fill a month) and **A** (the months fill a year), with micro divisions (minute every 15, a single mark at noon on the day bar, week every day, month every 7 days, year every month, with a wider gap at mid-year and a slightly different purple each quarter). The S bar is split per day (each weekday has its own shade of orange, Saturday and Sunday are turquoise blue, with the weekday initial inside each square) and the M bar per week of the month (a different green each). Below: HH:MM, the day of the month and the weekday.
* `time_progress`: four concentric rounded squares completing clockwise from the top (day of the year, day of the month, hour, minute) with HH:MM and the day in the center.
* `clock_date`: weekday, large HH:MM and the date.

> **Design note:** the keys are small and low resolution, and the key bezel hides the edges, so these widgets use a pure black background (also the flight radar), white small text instead of grey, and generous margins.

---

## ✈️ Flight Radar Widget (`action_type: flight_radar`)

Shows airplanes and helicopters inside a radius around home, using the free, keyless [adsb.fi](https://adsb.fi) ADS-B API (community receivers; good coverage around São Paulo). Routes (origin → destination) come from [adsbdb.com](https://www.adsbdb.com) and are cached per callsign for 6 hours.

* **Clear sky:** an airplane drawing with `SEM VOOS` (or `N NO RAIO` when aircraft are still around but past their display time, `OFFLINE` after 3 failed queries).
* **Each flight alternates 2 screens:**
  1. *Who:* airline (colored bar), flight number (or registration, e.g. `PS-EII`), aircraft type (`A320`, `AS50`…), route `GRU → POA`.
  2. *Where:* distance and compass point (`3,8 km NE`), a mini radar with you in the center and the aircraft drawn along its heading, altitude in meters with a climb/descent arrow, and speed in km/h.
* Several flights alternate (closest first; dots at the bottom show which one). A flight is shown while it is inside the radius; set `max_display_seconds` to cap that (e.g. 180 for a helicopter hovering nearby), after which it is shown again only if it leaves and re-enters the radius.
* Helicopters (ADS-B category `A7`) get a helicopter icon; emergency squawks (7500/7600/7700) turn the key red.
* Tap the key to query right away.

Set the home position in `server/.env` (the coordinates are rounded to ~1 km before being sent to the API; exact distances are computed locally):

```env
FLIGHT_RADAR_LATITUDE=-23.5505
FLIGHT_RADAR_LONGITUDE=-46.6333
```

and add the button in `server/config.yaml`:

```yaml
  - index: 12
    device_type: "widget"
    action_type: "flight_radar"
    label: "Radar"
    max_distance_km: 5        # radius around home
    poll_interval: 15         # seconds between queries (min 5)
    rotate_seconds: 5         # seconds per screen
    max_display_seconds: 0    # 0 = while inside the radius; or a limit in seconds
    facing: 0                 # direction you face when looking at the deck: 0 = N, 90 = L, 180 = S, 270 = O
```

`facing` rotates the mini radar so that "up" on the key is the direction you face when looking at the deck; a small `N` marker on the ring shows where north is.

---

### 4. USB Permissions on Linux (udev Rules)
To run this application as a non-root user (without `sudo`), you must grant your user permissions to access the D200 USB device.

1.  Plug in your D200 via USB.
2.  Run `lsusb` in your terminal to find the device's Vendor ID and Product ID:
    ```bash
    lsusb
    # Example output showing: Bus 001 Device 004: ID 2207:0018
    # 2207 is the Vendor ID (idVendor), 0018 is the Product ID (idProduct)
    ```
3.  Create a custom udev rule:
    ```bash
    sudo nano /etc/udev/rules.d/99-ulanzi-d200.rules
    ```
4.  Add the following line, replacing `2207` and `0018` with the actual Vendor/Product IDs from `lsusb`:
    ```udev
    SUBSYSTEMS=="usb", ATTRS{idVendor}=="2207", ATTRS{idProduct}=="0018", MODE="0666", GROUP="plugdev"
    ```
5.  Reload the udev rules:
    ```bash
    sudo udevadm control --reload-rules
    sudo udevadm trigger
    ```

---

## 🖥️ PC & Server Performance Monitoring Widgets (HTTP Pull via [LibreHardwareMonitor](https://librehardwaremonitor.com/))

The Stream Deck features multi-device performance monitoring widgets rendered in **3 vertical columns** (`CPU`/`MEM`/`TMP` or `GPU`/`RAM`/`TMP`). 

### Key Features & Architecture:
- **Polling**: remote PCs are queried every 10 s; the keys are redrawn every `sync_interval` seconds and not at all while the screen is off.
- **Local Server (`localhost`) Monitoring**: Monitors the host Linux server using physical RAM calculation (`(MemTotal - MemFree - Buffers - Cached - SReclaimable)`) and local thermal zone sensors.
- **Per-Button Configuration**: Each button can monitor a different device by configuring its own `ip`, `port`, `sync_interval`, and optional `temp_sensor` directly under its configuration block in `server/config.yaml`.
- **Dedicated GPU Monitor (`action_type: gpu_monitor`)**: Dedicated widget displaying GPU Core Load (`GPU`), VRAM Load (`RAM`), and GPU Temperature (`TMP`).
- **Custom Temperature Sensor Override (`temp_sensor`)**: Ability to specify target sensors (e.g., `temp_sensor: "Core (Tctl/Tdie)"` for AMD Ryzen CPUs or `temp_sensor: "GPU Core"` for NVIDIA/AMD GPUs).
- **Sensor Inspector Utility (`./list_sensors.sh`)**: Built-in CLI tool to scan and list all available temperature sensors from configured hosts.
- **Dynamic Continuous Scale Gradient**: Smooth RGB color interpolation from Green (`0%` / `20°C`) $\rightarrow$ Yellow (`50%` / `60°C`) $\rightarrow$ Red (`100%` / `100°C`).

### 1. Windows PC Configuration

To enable telemetry polling from the Linux host:

1. **Activate the LHM Web Server:**
   * Open **LibreHardwareMonitor** on your Windows PC.
   * Go to **Options** $\rightarrow$ **Web Server** $\rightarrow$ click **Run**.
   * *(Optional)* Go to **Options** $\rightarrow$ **Web Server** $\rightarrow$ **Port** to verify the port is set to `8085`.

2. **Open the Windows Firewall Port:**
   * Open **PowerShell** as **Administrator** on Windows and run:
     ```powershell
     New-NetFirewallRule -DisplayName "LibreHardwareMonitor WebServer" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8085
     ```

### 2. Sensor Inspector Tool (`./list_sensors.sh`)

Run the inspector tool from the root directory to discover temperature sensors on your devices:
```bash
./list_sensors.sh
```

### 3. Stream Deck Configuration (`server/config.yaml`)

Configure buttons individually in `server/config.yaml`:

```yaml
buttons:
  # Host Server Local Monitoring (Physical RAM + Host Temp)
  - index: 5
    device_type: "widget"
    action_type: "pc_monitor"
    label: "Servidor"
    ip: "localhost"
    sync_interval: 15

  # Remote PC CPU Monitoring with specific AMD Ryzen sensor
  - index: 6
    device_type: "widget"
    action_type: "pc_monitor"
    label: "PC Gamer"
    ip: "192.168.31.101"
    port: 8085
    sync_interval: 15
    temp_sensor: "Core (Tctl/Tdie)"

  # Remote PC Dedicated GPU Monitoring (RTX 5080)
  - index: 7
    device_type: "widget"
    action_type: "gpu_monitor"
    label: "RTX 5080"
    ip: "192.168.31.101"
    port: 8085
    sync_interval: 15
```

---

## 🚀 Running the Application

Always navigate to the `server/` directory before running command tools:

```bash
cd server
```

### Verification Suite
Run the automated test suite to verify configuration formatting, Pillow image drawing, screen sleep schedules, clock timezones, and the recursive LHM WMI telemetry parser:
```bash
./venv/bin/python verify.py
```

### Main Application
Run the Stream Deck application runner (automatically bootstraps venv, requirements, and launches in physical or simulator mode):
```bash
./run.sh
```

#### Console Keyboard Interface (Simulator Mode)
When `SIMULATOR_MODE=True` is enabled, the program launches an interactive console. 
*   **Trigger Keypress:** Type any mapped button index (e.g., `0`, `1`, `2`) and press `Enter` to simulate physical button clicks!
*   **Preview Renderings:** Check the `server/output_sim/` directory. You will see visual files like `button_0.png` updating dynamically to show exactly what would render on the physical LCD screens!
*   **Clock interaction:** Clicking the clock key temporarily renders the current Date (`DD/MM`) for 3 seconds before automatically reverting to time (`HH:MM`).
*   **Quit:** Type `q`, `exit`, or press `Ctrl+C` to shut down gracefully.

---

## 🖥️ Systemd Daemon Service Management (Root Directory)

You can manage the background runner daemon directly from the repository root:
*   **Start & Enable Service:** Run `./start_service.sh` (installs and starts the systemd service to run on Linux boot).
*   **Stop & Disable Service:** Run `./stop_service.sh` (stops and disables the background systemd service).
*   **Restart:** Run `./restart_service.sh`, needed after changing the code or `config.yaml`.

### Logs and daily rotation
By default the service output goes to the system journal (`journalctl -u streamdeck`). To write it to `server/logs/streamdeck.log` instead, rotated daily by `logrotate` and keeping only the previous day, run once (needs `sudo`; restarts the service):

```bash
./server/deploy/install_logrotate.sh
```

The files in `server/deploy/` assume the project is in `/home/zee/code/streamdeck` and runs as user `zee`; adjust them for another setup.

Button images are only uploaded to the D200 when they change.

---

## 🙏 Credits & Acknowledgements

This project makes use of the following awesome open-source projects and libraries:

*   **[`strmdck`](https://pypi.org/project/strmdck/)**: Python library for communication and hardware interface with the Ulanzi D200 Stream Controller.
*   **[LibreHardwareMonitor](https://librehardwaremonitor.com/)**: Open-source software for monitoring CPU, GPU, RAM, and Disk performance telemetry.
*   **[Philips Hue API](https://developers.meethue.com/)**: Local REST API for Philips Hue bridge and smart device control.
*   **[adsb.fi](https://adsb.fi)**: Free, community-run ADS-B open-data API that provides the live aircraft positions for the flight radar.
*   **[adsbdb](https://www.adsbdb.com)**: Free API for flight routes (origin → destination) by callsign.
*   **[Open-Meteo](https://open-meteo.com/)**: Free, keyless weather forecast API behind the weather widgets.
*   **[Pillow (PIL)](https://python-pillow.org/)**: Python Imaging Library used for real-time dynamic key screen rendering.
*   **[Google Antigravity](https://deepmind.google/) & [Google Gemini](https://gemini.google.com/)**: AI pair programming platform and models used to architect, build, debug, and document this codebase.
*   **[Claude](https://claude.ai/) & [Claude Code](https://claude.com/claude-code)**: Anthropic's AI assistant and coding agent, used to build the weather panel and graph widgets, fix timezone handling, and maintain this documentation.

---

*Built with ❤️ using **Google Antigravity**, **Google Gemini** & **Claude**.*
