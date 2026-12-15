import os
import logging
import time
import threading
import asyncio
from datetime import datetime
import math
import calendar
from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageChops
import unicodedata
from flight_service import compass_point as compass_point_pt

def strip_accents(text: str) -> str:
    """Drops accents only for the fallback Pillow font, which has no such glyphs: 'Aviões' -> 'Avioes'."""
    if os.path.exists(FONT_PATH):
        return text or ""
    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))

# Bold face that stays readable at small sizes (package fonts-liberation)
FONT_PATH = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"

def load_font(size):
    """The D200 text font; falls back to the Pillow built-in one where it is not installed."""
    try:
        return ImageFont.truetype(FONT_PATH, int(size))
    except OSError:
        return ImageFont.load_default(size=size)

# Set up logging format
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

def get_color_for_temp(temp: float) -> tuple:
    """
    Computes an interpolated RGB color for a given temperature based on thresholds:
    <= 0: White (255, 255, 255)
    10: Cyan (0, 255, 255)
    24: Blue (0, 0, 255)
    30: Orange (255, 165, 0)
    >= 50: Red (255, 0, 0)
    """
    points = [
        (0.0, (255, 255, 255)),
        (10.0, (0, 255, 255)),
        (24.0, (0, 0, 255)),
        (30.0, (255, 165, 0)),
        (50.0, (255, 0, 0))
    ]
    if temp <= points[0][0]:
        return points[0][1]
    if temp >= points[-1][0]:
        return points[-1][1]
    for i in range(len(points) - 1):
        t1, c1 = points[i]
        t2, c2 = points[i+1]
        if t1 <= temp <= t2:
            factor = (temp - t1) / (t2 - t1)
            r = int(round(c1[0] + (c2[0] - c1[0]) * factor))
            g = int(round(c1[1] + (c2[1] - c1[1]) * factor))
            b = int(round(c1[2] + (c2[2] - c1[2]) * factor))
            return (r, g, b)
    return (0, 0, 0)

def get_scale_color(pct: float) -> tuple:
    """
    Smooth gradient color interpolation based on percentage (0% Green -> 50% Yellow -> 100% Red).
    """
    if pct is None:
        return (100, 100, 100) # Gray fallback
    p = min(100.0, max(0.0, float(pct))) / 100.0
    green_color = (46, 213, 115)   # #2ed573 Bright Green
    yellow_color = (255, 200, 0)   # #ffc800 Golden Yellow
    red_color = (255, 40, 40)      # #ff2828 Vibrant Red

    if p <= 0.5:
        factor = p / 0.5
        r = int(round(green_color[0] + (yellow_color[0] - green_color[0]) * factor))
        g = int(round(green_color[1] + (yellow_color[1] - green_color[1]) * factor))
        b = int(round(green_color[2] + (yellow_color[2] - green_color[2]) * factor))
    else:
        factor = (p - 0.5) / 0.5
        r = int(round(yellow_color[0] + (red_color[0] - yellow_color[0]) * factor))
        g = int(round(yellow_color[1] + (red_color[1] - yellow_color[1]) * factor))
        b = int(round(yellow_color[2] + (red_color[2] - yellow_color[2]) * factor))
    return (r, g, b)

class DeckManager:
    """
    Manages communication with the Ulanzi D200 Stream Deck.
    Features a robust Simulator Mode that saves button screens as PNG images for visual verification.
    """
    SMALL_WINDOW_INDEX = 13  # grid cell of the wide info screen (manifest cell 3_2)
    SMALL_WINDOW_SIZE = (458, 196)
    SMALL_WINDOW_BG_NAME = "small_window_bg.png"
    CACHE_GRACE_MS = 30000  # keep superseded button images this long so in-flight USB uploads can still read them

    def __init__(self, simulator_mode: bool = False, font_size_label: int = 30, font_size_status: int = 30, margin_label: int = 10, margin_status: int = 60, small_window_mode: int = 0, debounce_seconds: float = 0.35, reconnect_seconds: float = 10.0, small_window_background: str = ""):
        self.simulator_mode = simulator_mode
        self.has_hardware = not self.simulator_mode
        self.deck = None
        self.callbacks = []
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.output_sim_dir = os.path.join(base_dir, "output_sim")
        self.cache_dir = os.path.join(base_dir, ".cache", "icons", "_generated")
        self.font_size_label = font_size_label
        self.font_size_status = font_size_status
        self.margin_label = margin_label
        self.margin_status = margin_status
        self.small_window_mode = small_window_mode
        self.debounce_seconds = float(debounce_seconds)
        self.reconnect_seconds = max(1.0, float(reconnect_seconds))
        self.small_window_background = (small_window_background or "").strip()
        self.last_press_time = {}
        # Long press: {button_index: {"on": seconds, "off": seconds}} and in-flight press state
        self.long_press_config = {}
        self.long_press_callback = None
        self._press_state = {}
        self._press_lock = threading.Lock()
        os.makedirs(self.cache_dir, exist_ok=True)
        self.screen_on = True
        self.wake_callback = None

        if self.simulator_mode:
            logging.info("DeckManager: Initialized in SIMULATOR MODE. Generated images will be saved to output_sim/")
            # Create simulator output directory safely
            os.makedirs(self.output_sim_dir, exist_ok=True)
        else:
            logging.info("DeckManager: Initializing physical Ulanzi D200 Stream Deck connection...")
            self.active_buttons = {i: None for i in range(13)}
            self._init_small_window_background()
            self.first_update = True
            self._update_timer = None
            # Pixel data last stored per button, to skip uploading a page that would not change
            self._last_pixels = {}
            
            # Start background asyncio loop thread
            self.loop = asyncio.new_event_loop()
            self.loop_thread = threading.Thread(target=self._run_async_loop, daemon=True)
            self.loop_thread.start()

    async def _async_small_screen_reset(self):
        try:
            logging.info("DeckManager: Performing small screen reset sequence...")
            # 0. Hide default screen title/logo
            try:
                self.deck.set_label_style({'show_title': False}, force=True)
                logging.info("DeckManager: Set label style to show_title=False")
            except Exception as le:
                logging.error(f"DeckManager: Failed to set label style: {le}")

            # 1. Temporarily switch to BACKGROUND mode (2) to reset screen buffer
            self.deck.set_small_window_mode(2)
            self.deck.restore_small_window()
            await asyncio.sleep(0.3)
            
            # 2. Revert back to the configured user mode (e.g. CLOCK or STATS)
            self.deck.set_small_window_mode(self.small_window_mode)
            self.deck.restore_small_window()
            logging.info(f"DeckManager: Small screen reset completed. Applied mode: {self.small_window_mode}")
        except Exception as e:
            logging.error(f"DeckManager: Failed to set small window mode sequence: {e}")

    def _run_async_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.create_task(self._hw_supervisor())
        self.loop.run_forever()

    def _init_small_window_background(self):
        """
        Replaces the D200 factory logo behind the clock/stats screen. The info screen shows the image
        uploaded for its grid cell with the page, so a solid black (or custom) image removes the logo.
        small_window_background: "" = solid black, "default" = keep the factory logo, otherwise an image path.
        """
        setting = self.small_window_background
        if setting.lower() == "default":
            return
        try:
            if setting:
                path = setting if os.path.isabs(setting) else os.path.join(os.path.dirname(os.path.abspath(__file__)), setting)
                with Image.open(path) as src:
                    img = ImageOps.fit(src.convert("RGB"), self.SMALL_WINDOW_SIZE)
            else:
                img = Image.new("RGB", self.SMALL_WINDOW_SIZE, (0, 0, 0))
            img.save(os.path.join(self.cache_dir, self.SMALL_WINDOW_BG_NAME))
            self.active_buttons[self.SMALL_WINDOW_INDEX] = {'name': '', 'icon': self.SMALL_WINDOW_BG_NAME}
        except Exception as e:
            logging.error(f"DeckManager: Failed to prepare small window background '{setting}': {e}")

    def _quiet_hw_library(self):
        """Drops the per-upload messages strmdck prints; its error messages still go through."""
        try:
            from strmdck.devices import ulanzi_d200
        except ImportError:
            return

        def filtered_print(*args, **kwargs):
            if args and str(args[0]).startswith(("send_zip", "Generating dummy string")):
                return
            print(*args, **kwargs)

        ulanzi_d200.print = filtered_print

    def _connect_hw(self):
        from strmdck.device_manager import auto_connect
        self._quiet_hw_library()
        try:
            return auto_connect()
        except Exception as e:
            logging.error(f"DeckManager: Error while connecting to USB hardware: {e}")
            return None

    async def _hw_supervisor(self):
        """
        Keeps the D200 connected: connects, serves key events until the device is lost, then
        sleeps and retries. Sleeping between attempts keeps a missing device from burning CPU.
        """
        waiting_logged = False
        while True:
            deck = self._connect_hw()
            if not deck:
                if not waiting_logged:
                    logging.warning(f"DeckManager: Ulanzi D200 not found on USB. Retrying every {self.reconnect_seconds:.0f}s...")
                    waiting_logged = True
                await asyncio.sleep(self.reconnect_seconds)
                continue

            waiting_logged = False
            self.deck = deck
            logging.info("DeckManager: Physical Ulanzi D200 Stream Deck connected successfully!")
            keep_alive_task = None
            try:
                await self._async_small_screen_reset()
                self.deck.set_brightness(80 if self.screen_on else 0, True)
                if self.active_buttons and any(self.active_buttons.values()):
                    await self._async_set_buttons(dict(self.active_buttons))
                keep_alive_task = self.loop.create_task(self._hw_keep_alive_loop())
                await self._hw_read_loop()
            except Exception as e:
                logging.error(f"DeckManager: Hardware session error: {e}")
            finally:
                if keep_alive_task:
                    keep_alive_task.cancel()
                self._drop_hw()

            logging.warning(f"DeckManager: Lost connection to Ulanzi D200. Retrying in {self.reconnect_seconds:.0f}s...")
            await asyncio.sleep(self.reconnect_seconds)

    def _drop_hw(self):
        deck, self.deck = self.deck, None
        if deck:
            try:
                deck.close()
            except Exception as e:
                logging.debug(f"DeckManager: Error closing lost device: {e}")

    async def _hw_read_loop(self):
        """Returns when the device stops delivering packets (unplugged or read error)."""
        try:
            async for action in self.deck.read_packet():
                if action and hasattr(action, 'index'):
                    self._on_hardware_keypress(action.index, action.pressed)
        except Exception as e:
            logging.error(f"DeckManager: Error in hardware read loop: {e}")

    async def _hw_keep_alive_loop(self):
        while True:
            if not self.deck or not self.has_hardware:
                break
            try:
                # keep_alive() automatically updates the small information screen
                self.deck.keep_alive()
            except Exception as e:
                logging.error(f"DeckManager: Error in keep alive loop: {e}")
            await asyncio.sleep(1)

    def _hw_update_buttons(self):
        # Debounce the hardware update by 0.2 seconds to avoid USB flooding
        if self._update_timer:
            self._update_timer.cancel()
        
        self._update_timer = threading.Timer(0.2, self._push_to_hw)
        self._update_timer.start()

    def _push_to_hw(self):
        self._update_timer = None
        buttons_copy = dict(self.active_buttons)
        asyncio.run_coroutine_threadsafe(
            self._async_set_buttons(buttons_copy),
            self.loop
        )

    async def _async_set_buttons(self, buttons):
        try:
            # Force update_only=False to prevent D200 partial update bug that blanks other buttons
            update_only = False
            logging.debug(f"DeckManager: Uploading page to D200 (update_only={update_only}, buttons={list(buttons.keys())})...")
            deck = self.deck
            if not deck:
                logging.warning("DeckManager: D200 not connected; button page will be sent on reconnect.")
                return
            deck.set_buttons(buttons, update_only=update_only)
            self.first_update = False
        except Exception as e:
            logging.error(f"DeckManager: Failed to set hardware buttons: {e}")
            # Let the next redraw retry even if its image is the same
            self._last_pixels.clear()

    def register_callback(self, callback):
        """
        Registers a callback function to handle button presses.
        Callback signature: func(button_index: int)
        """
        self.callbacks.append(callback)

    def register_wake_callback(self, callback):
        """
        Registers a callback function to handle screen wake events.
        """
        self.wake_callback = callback

    def set_screen_brightness(self, brightness: int):
        """
        Sets screen brightness thread-safely (brightness range 0-100).
        """
        logging.info(f"DeckManager: Setting screen brightness to {brightness}%")
        if self.simulator_mode:
            logging.info(f"DeckManager (SIM): Screen brightness updated to {brightness}%")
            return

        if self.deck and self.has_hardware:
            try:
                self.loop.call_soon_threadsafe(self.deck.set_brightness, brightness, True)
            except Exception as e:
                logging.error(f"DeckManager: Failed to write screen brightness to hardware: {e}")

    def _trigger_callbacks(self, button_index: int):
        """
        Triggers all registered button callbacks safely.
        """
        for callback in self.callbacks:
            try:
                callback(button_index)
            except Exception as e:
                logging.error(f"DeckManager: Error in button callback for index {button_index}: {e}")

    def register_long_press_callback(self, callback):
        """
        Registers callback(button_index, action) invoked when a hold threshold is reached.
        action is "on" or "off".
        """
        self.long_press_callback = callback

    def set_long_press_config(self, button_index: int, thresholds: dict):
        """
        Enables long press on a button. thresholds maps action ("on"/"off") to hold seconds.
        Buttons with long press fire their normal (short) callbacks on release instead of on press.
        """
        thresholds = {a: float(s) for a, s in thresholds.items() if a in ("on", "off") and s and float(s) > 0}
        if thresholds:
            self.long_press_config[button_index] = thresholds
        else:
            self.long_press_config.pop(button_index, None)

    def _fire_long_press(self, key_index: int, action: str, token: object):
        with self._press_lock:
            state = self._press_state.get(key_index)
            if not state or state["token"] is not token:
                return
            state["fired"] = True
        logging.info(f"DeckManager: Long press ({action}) on button {key_index}")
        if self.long_press_callback:
            try:
                self.long_press_callback(key_index, action)
            except Exception as e:
                logging.error(f"DeckManager: Error in long press callback for index {key_index}: {e}")

    def _cancel_press(self, key_index: int):
        """Drops in-flight press state and returns it (None if there was none)."""
        with self._press_lock:
            state = self._press_state.pop(key_index, None)
        if state:
            for timer in state["timers"]:
                timer.cancel()
        return state

    def _on_hardware_keypress(self, key_index: int, pressed: bool):
        """
        Internal handler for hardware button events.
        Triggers action on key press with debouncing. Buttons with long press configured
        trigger the short action on release (if no hold threshold was reached).
        """
        if not pressed:
            held = time.time() - self.last_press_time.get(key_index, 0.0)
            logging.info(f"DeckManager: Hardware Key Released: {key_index} (held {held:.2f}s)")
            state = self._cancel_press(key_index)
            if state and not state["fired"]:
                self._trigger_callbacks(key_index)
            return

        now = time.time()
        last_time = self.last_press_time.get(key_index, 0.0)
        elapsed = now - last_time
        if elapsed < self.debounce_seconds:
            logging.info(f"DeckManager: Debounced keypress on button {key_index} ({elapsed:.3f}s < {self.debounce_seconds}s)")
            return

        self.last_press_time[key_index] = now
        logging.info(f"DeckManager: Hardware Key Pressed: {key_index}")

        if not self.screen_on:
            self.screen_on = True
            self.set_screen_brightness(80)
            logging.info("DeckManager: Intercepted keypress to wake up the screen. Consumed press.")
            if self.wake_callback:
                try:
                    self.wake_callback()
                except Exception as e:
                    logging.error(f"DeckManager: Error in wake callback: {e}")
            return # Discard this keypress!

        thresholds = self.long_press_config.get(key_index)
        if not thresholds:
            self._trigger_callbacks(key_index)
            return

        self._cancel_press(key_index)
        token = object()
        timers = [threading.Timer(secs, self._fire_long_press, args=(key_index, action, token))
                  for action, secs in sorted(thresholds.items(), key=lambda kv: kv[1])]
        with self._press_lock:
            self._press_state[key_index] = {"token": token, "timers": timers, "fired": False}
        for timer in timers:
            timer.daemon = True
            timer.start()

    def simulate_press(self, button_index: int, force: bool = False) -> bool:
        """
        Triggered in Simulator Mode to emulate pressing a button.
        Returns True if the press was processed, False if debounced or consumed by wake-up.
        """
        if not force:
            now = time.time()
            last_time = self.last_press_time.get(button_index, 0.0)
            elapsed = now - last_time
            if elapsed < self.debounce_seconds:
                logging.info(f"DeckManager (SIM): Debounced keypress on button {button_index} ({elapsed:.3f}s < {self.debounce_seconds}s)")
                return False
            self.last_press_time[button_index] = now

        logging.info(f"DeckManager (SIM): Emulating button press for index: {button_index}")
        if not self.screen_on:
            self.screen_on = True
            self.set_screen_brightness(80)
            logging.info("DeckManager (SIM): Intercepted simulated keypress to wake up the screen. Consumed press.")
            if self.wake_callback:
                try:
                    self.wake_callback()
                except Exception as e:
                    logging.error(f"DeckManager: Error in wake callback: {e}")
            return False # Discard simulated press!

        self._trigger_callbacks(button_index)
        return True

    def reset_debounce(self, button_index: int = None):
        """
        Resets the debounce timer for a specific button or all buttons.
        """
        if button_index is None:
            self.last_press_time.clear()
        else:
            self.last_press_time.pop(button_index, None)

    @staticmethod
    def _draw_weather_icon(draw, center_x, center_y, weather_type, fg_color, accent=None):
        accent = accent or fg_color
        # Custom premium weather graphics
        if weather_type == "clear":
            # Draw a glowing sun
            sun_r = 18
            draw.ellipse([center_x - sun_r, center_y - sun_r, center_x + sun_r, center_y + sun_r], fill=None, outline=fg_color, width=3)
            # 8 radiating rays
            ray_len = 8
            for angle in range(0, 360, 45):
                rad = math.radians(angle)
                x1 = center_x + (sun_r + 4) * math.cos(rad)
                y1 = center_y + (sun_r + 4) * math.sin(rad)
                x2 = center_x + (sun_r + 4 + ray_len) * math.cos(rad)
                y2 = center_y + (sun_r + 4 + ray_len) * math.sin(rad)
                draw.line([x1, y1, x2, y2], fill=fg_color, width=2)
        elif weather_type == "clear_night":
            # Crescent moon: a disc with an offset disc carved out, drawn through a mask so it
            # works on both transparent icon canvases and solid button backgrounds
            moon_r = 20
            mask = Image.new("L", (2 * moon_r + 1, 2 * moon_r + 1), 0)
            mdraw = ImageDraw.Draw(mask)
            mdraw.ellipse([0, 0, 2 * moon_r, 2 * moon_r], fill=255)
            cut_x, cut_y, cut_r = moon_r + 11, moon_r - 8, 17
            mdraw.ellipse([cut_x - cut_r, cut_y - cut_r, cut_x + cut_r, cut_y + cut_r], fill=0)
            mx, my = center_x - 4, center_y + 2
            draw.bitmap((mx - moon_r, my - moon_r), mask, fill=fg_color)
            # Two small sparkling stars in the carved-out side
            for sx, sy, s in ((center_x + 17, center_y - 16, 5), (center_x + 22, center_y + 2, 3)):
                draw.line([sx - s, sy, sx + s, sy], fill=accent, width=2)
                draw.line([sx, sy - s, sx, sy + s], fill=accent, width=2)
        elif weather_type == "clouds":
            # Fluffy Cloud shape
            draw.ellipse([center_x - 22, center_y - 5, center_x - 5, center_y + 12], fill=fg_color)
            draw.ellipse([center_x - 13, center_y - 18, center_x + 13, center_y + 12], fill=fg_color)
            draw.ellipse([center_x + 5, center_y - 5, center_x + 22, center_y + 12], fill=fg_color)
            draw.rectangle([center_x - 18, center_y + 3, center_x + 18, center_y + 12], fill=fg_color)
        elif weather_type == "rain":
            # Cloud with raindrops
            draw.ellipse([center_x - 22, center_y - 10, center_x - 5, center_y + 7], fill=fg_color)
            draw.ellipse([center_x - 13, center_y - 23, center_x + 13, center_y + 7], fill=fg_color)
            draw.ellipse([center_x + 5, center_y - 10, center_x + 22, center_y + 7], fill=fg_color)
            draw.rectangle([center_x - 18, center_y - 2, center_x + 18, center_y + 7], fill=fg_color)
            # Raindrops
            draw.line([center_x - 10, center_y + 13, center_x - 13, center_y + 21], fill=accent, width=2)
            draw.line([center_x, center_y + 13, center_x - 3, center_y + 21], fill=accent, width=2)
            draw.line([center_x + 10, center_y + 13, center_x + 7, center_y + 21], fill=accent, width=2)
        elif weather_type == "thunderstorm":
            # Cloud with lightning bolt
            draw.ellipse([center_x - 22, center_y - 10, center_x - 5, center_y + 7], fill=fg_color)
            draw.ellipse([center_x - 13, center_y - 23, center_x + 13, center_y + 7], fill=fg_color)
            draw.ellipse([center_x + 5, center_y - 10, center_x + 22, center_y + 7], fill=fg_color)
            draw.rectangle([center_x - 18, center_y - 2, center_x + 18, center_y + 7], fill=fg_color)
            # Lightning zigzag
            draw.line([center_x + 3, center_y + 11, center_x - 3, center_y + 17], fill=accent, width=2)
            draw.line([center_x - 3, center_y + 17, center_x + 2, center_y + 17], fill=accent, width=2)
            draw.line([center_x + 2, center_y + 17, center_x - 3, center_y + 24], fill=accent, width=2)
        elif weather_type == "snow":
            # Cloud with snow crosses
            draw.ellipse([center_x - 22, center_y - 10, center_x - 5, center_y + 7], fill=fg_color)
            draw.ellipse([center_x - 13, center_y - 23, center_x + 13, center_y + 7], fill=fg_color)
            draw.ellipse([center_x + 5, center_y - 10, center_x + 22, center_y + 7], fill=fg_color)
            draw.rectangle([center_x - 18, center_y - 2, center_x + 18, center_y + 7], fill=fg_color)
            # Snowflake crosses
            draw.line([center_x - 10, center_y + 15, center_x - 6, center_y + 15], fill=accent, width=2)
            draw.line([center_x - 8, center_y + 13, center_x - 8, center_y + 17], fill=accent, width=2)
            draw.line([center_x + 8, center_y + 15, center_x + 4, center_y + 15], fill=accent, width=2)
            draw.line([center_x + 6, center_y + 13, center_x + 6, center_y + 17], fill=accent, width=2)
        elif weather_type == "mist":
            # Horizontal fog/breeze lines
            draw.rectangle([center_x - 22, center_y - 9, center_x + 22, center_y - 6], fill=fg_color)
            draw.rectangle([center_x - 13, center_y - 2, center_x + 18, center_y + 1], fill=fg_color)
            draw.rectangle([center_x - 18, center_y + 5, center_x + 13, center_y + 8], fill=fg_color)

    WEEKDAYS_PT = ("SEG", "TER", "QUA", "QUI", "SEX", "SÁB", "DOM")
    # weather type -> (main color, accent for drops / bolt / flakes)
    WEATHER_ICON_COLORS = {
        "clear": ((255, 205, 50), None),
        "clear_night": ((235, 225, 175), (255, 240, 190)),
        "clouds": ((245, 245, 250), None),
        "rain": ((150, 165, 190), (80, 170, 255)),
        "thunderstorm": ((125, 130, 155), (255, 215, 60)),
        "snow": ((170, 185, 205), (255, 255, 255)),
        "mist": ((175, 180, 190), None),
    }

    @staticmethod
    def _soft_temp_color(temp: float) -> tuple:
        """Temperature gradient color lightened so it stays readable on a black background."""
        r, g, b = get_color_for_temp(temp)
        return (int(r + (255 - r) * 0.4), int(g + (255 - g) * 0.4), int(b + (255 - b) * 0.4))

    def _paste_weather_icon(self, img, cx, cy, weather_type, scale=1.0):
        icon = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        color, accent = self.WEATHER_ICON_COLORS.get(weather_type, ((255, 255, 255), None))
        self._draw_weather_icon(ImageDraw.Draw(icon), 32, 32, weather_type, color, accent)
        size = int(64 * scale)
        if size > 64:
            # Upscale in blocks then downsample, which antialiases the 1px geometric edges
            icon = icon.resize((256, 256), Image.NEAREST).resize((size, size), Image.LANCZOS)
        elif size != 64:
            icon = icon.resize((size, size), Image.LANCZOS)
        img.paste(icon, (int(cx - size / 2), int(cy - size / 2)), icon)

    @staticmethod
    def _draw_drop(draw, x, y, color, h=14):
        """Small raindrop with its tip at (x, y)."""
        w = h * 0.36
        draw.polygon([(x, y), (x - w, y + h * 0.6), (x + w, y + h * 0.6)], fill=color)
        draw.ellipse([x - w, y + h * 0.3, x + w, y + h], fill=color)

    def _draw_rain_chance(self, draw, x, y, pop, right_aligned=False):
        pct = int(round(pop * 100))
        if pct < 30:
            return
        font = load_font(16)
        label = f"{pct}%"
        tw = draw.textlength(label, font=font)
        total = 10 + 4 + tw
        x0 = x - total if right_aligned else x - total / 2
        self._draw_drop(draw, x0 + 5, y, (110, 175, 255), h=14)
        draw.text((x0 + 14, y + 7), label, font=font, fill=(150, 200, 255), anchor="lm")

    def _draw_weather_current(self, img, draw, current: dict, today: dict, left_w: int = 148) -> int:
        """Draws the left 'AGORA' block shared by the weather panels and returns its width."""
        height = self.SMALL_WINDOW_SIZE[1]
        f = lambda size: load_font(size)
        white = (255, 255, 255)
        draw.text((10, 8), "AGORA", font=f(22), fill=white, anchor="lt")
        self._paste_weather_icon(img, left_w // 2, 58, current.get("type", "clear"), scale=1.3)
        cur_temp = current.get('temp', 0)
        draw.text((left_w // 2, 96), f"{int(round(cur_temp))}°", font=f(54), fill=self._soft_temp_color(cur_temp), anchor="mt")
        if today:
            lo_t, hi_t = today['min_temp'], today['max_temp']
            lo_s, hi_s = f"{int(round(lo_t))}°", f"{int(round(hi_t))}°"
            sep = " / "
            fr = f(26)
            total = draw.textlength(lo_s, font=fr) + draw.textlength(sep, font=fr) + draw.textlength(hi_s, font=fr)
            x = left_w / 2 - total / 2
            for txt, col in ((lo_s, self._soft_temp_color(lo_t)), (sep, white), (hi_s, self._soft_temp_color(hi_t))):
                draw.text((x, 150), txt, font=fr, fill=col, anchor="lt")
                x += draw.textlength(txt, font=fr)
        if current.get("pop", 0) >= 0.3:
            self._draw_rain_chance(draw, left_w - 8, 8, current["pop"], right_aligned=True)
        draw.line([left_w, 14, left_w, height - 23], fill=(55, 55, 62), width=2)
        return left_w

    def render_weather_panel(self, current: dict, today: dict, days: list):
        """
        Renders the 458x196 weather panel: current conditions + today's range on the left,
        followed by one column per upcoming day (weekday, icon, max/min with a range bar, rain chance).
        current: {temp, pop, type}; today: {min_temp, max_temp}; days: [{date(ISO), min_temp, max_temp, type, pop}]
        """
        width, height = self.SMALL_WINDOW_SIZE
        img = Image.new("RGB", (width, height), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        f = lambda size: load_font(size)
        white = (255, 255, 255)

        left_w = self._draw_weather_current(img, draw, current, today)

        # --- Day columns ---
        days = days[:4]
        if not days:
            return img
        col_x0 = left_w + 6
        col_w = (width - col_x0 - 4) / len(days)
        for i, day in enumerate(days):
            cx = col_x0 + col_w * (i + 0.5)
            try:
                wd = self.WEEKDAYS_PT[datetime.fromisoformat(day["date"]).weekday()]
            except Exception:
                wd = "---"
            draw.text((cx, 8), wd, font=f(24), fill=white, anchor="mt")
            self._paste_weather_icon(img, cx, 56, day.get("type", "clear"), scale=1.0)
            draw.text((cx, 82), f"{int(round(day['max_temp']))}°", font=f(32), fill=self._soft_temp_color(day["max_temp"]), anchor="mt")
            draw.text((cx, 118), f"{int(round(day['min_temp']))}°", font=f(32), fill=self._soft_temp_color(day["min_temp"]), anchor="mt")
            self._draw_rain_chance(draw, cx, 158, day.get("pop", 0))
        return img

    def update_weather_panel(self, current: dict, today: dict, days: list):
        """
        Renders the weather panel and shows it on the wide info screen (small window cell).
        """
        img = self.render_weather_panel(current, today, days)
        if self.simulator_mode:
            try:
                img.save(os.path.join(self.output_sim_dir, "weather_panel.png"))
            except Exception as e:
                logging.error(f"DeckManager (SIM): Failed to save weather panel: {e}")
            return
        self._store_hw_image(self.SMALL_WINDOW_INDEX, img)

    WEATHER_GRAPH_MAX_RAIN_MM = 30.0  # rain per 3 h that fills the graph height (very heavy rain)

    def render_weather_graph(self, current: dict, today: dict, hourly: list):
        """
        Renders the 458x196 weather graph: the same current-conditions block as the weather panel,
        followed by one bar per 3-hour forecast (height = temperature on a 0-40 scale, color = temperature
        scale). A dotted gray line marks each midnight.
        hourly: [{date(ISO), temp, rain(mm per 3 h)}] in chronological order.
        A translucent blue curve over the bars shows the rain, 0 to WEATHER_GRAPH_MAX_RAIN_MM.
        """
        width, height = self.SMALL_WINDOW_SIZE
        img = Image.new("RGB", (width, height), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        left_w = self._draw_weather_current(img, draw, current, today)
        if not hourly:
            return img

        x0, x1 = left_w + 12, width - 8
        top, bottom = 30, height - 25
        t_min, t_max = 0.0, 40.0
        slot = (x1 - x0) / len(hourly)
        bar_w = max(2, int(slot) - 2)
        for i, item in enumerate(hourly):
            sx = x0 + slot * i
            temp = item["temp"]
            frac = min(max((temp - t_min) / (t_max - t_min), 0.0), 1.0)
            bar_h = max(2, int(round((bottom - top) * frac)))
            bx = int(sx + (slot - bar_w) / 2)
            draw.rectangle([bx, bottom - bar_h, bx + bar_w - 1, bottom], fill=self._soft_temp_color(temp))
            if i > 0 and item["date"] != hourly[i - 1]["date"]:
                lx = int(round(sx))
                for y in range(top - 6, bottom, 6):
                    draw.line([lx, y, lx, y + 2], fill=(255, 255, 255), width=2)

        self._draw_rain_curve(img, hourly, x0, slot, top, bottom)
        draw = ImageDraw.Draw(img)

        # Weekday label centered over each day's run of bars (skipped when the run is too narrow)
        label_font = load_font(16)
        start = 0
        for i in range(1, len(hourly) + 1):
            if i == len(hourly) or hourly[i]["date"] != hourly[start]["date"]:
                try:
                    wd = self.WEEKDAYS_PT[datetime.fromisoformat(hourly[start]["date"]).weekday()]
                except Exception:
                    wd = ""
                seg_x0, seg_x1 = x0 + slot * start, x0 + slot * i
                if wd and draw.textlength(wd, font=label_font) + 4 <= seg_x1 - seg_x0:
                    draw.text(((seg_x0 + seg_x1) / 2, 4), wd, font=label_font, fill=(255, 255, 255), anchor="mt")
                start = i
        return img

    @staticmethod
    def _monotone_curve(pts: list, steps: int = 8) -> list:
        """
        Smooth curve through equally spaced points using a monotone cubic (PCHIP / Fritsch-Carlson)
        spline: between two points it never goes above the larger or below the smaller one, so a
        rain peak is never drawn higher than the forecast and the curve never dips below 0 mm.
        """
        n = len(pts)
        if n < 2:
            return list(pts)
        h = pts[1][0] - pts[0][0]
        d = [(pts[i + 1][1] - pts[i][1]) / h for i in range(n - 1)]
        m = [d[0]] + [
            0.0 if d[i - 1] * d[i] <= 0 else 2 * d[i - 1] * d[i] / (d[i - 1] + d[i])  # harmonic mean
            for i in range(1, n - 1)
        ] + [d[-1]]
        curve = []
        for i in range(n - 1):
            (x0, y0), (_, y1) = pts[i], pts[i + 1]
            for k in range(steps):
                t = k / steps
                t2, t3 = t * t, t * t * t
                y = ((2 * t3 - 3 * t2 + 1) * y0 + (t3 - 2 * t2 + t) * h * m[i]
                     + (-2 * t3 + 3 * t2) * y1 + (t3 - t2) * h * m[i + 1])
                curve.append((x0 + h * t, y))
        curve.append(pts[-1])
        return curve

    def _draw_rain_curve(self, img, hourly: list, x0: float, slot: float, top: int, bottom: int):
        """Draws the rain as a smooth translucent white area (with a solid edge only where it rains) over the bars."""
        if not any(h.get("rain", 0) > 0 for h in hourly):
            return
        rain_h = bottom - top
        pts = [
            (x0 + slot * (i + 0.5), bottom - rain_h * min(max(h.get("rain", 0.0) / self.WEATHER_GRAPH_MAX_RAIN_MM, 0.0), 1.0))
            for i, h in enumerate(hourly)
        ]
        curve = [(x, min(max(y, top), bottom)) for x, y in self._monotone_curve(pts)]
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        odraw.polygon(curve + [(curve[-1][0], bottom), (curve[0][0], bottom)], fill=(255, 255, 255, 120))
        # Edge only where there is rain: skip the segments lying on the 0 mm baseline
        for a, b in zip(curve, curve[1:]):
            if a[1] < bottom - 0.5 or b[1] < bottom - 0.5:
                odraw.line([a, b], fill=(255, 255, 255, 255), width=2)
        img.paste(Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB"))

    def update_weather_graph(self, current: dict, today: dict, hourly: list):
        img = self.render_weather_graph(current, today, hourly)
        if self.simulator_mode:
            try:
                img.save(os.path.join(self.output_sim_dir, "weather_graph.png"))
            except Exception as e:
                logging.error(f"DeckManager (SIM): Failed to save weather graph: {e}")
            return
        self._store_hw_image(self.SMALL_WINDOW_INDEX, img)

    # ------------------------------------------------------------------ flight radar
    # airline short name -> accent color of the top bar
    FLIGHT_AIRLINE_COLORS = {
        "LATAM": (232, 17, 91), "LATAM CARGO": (232, 17, 91), "GOL": (255, 112, 32),
        "AZUL": (0, 110, 215), "AZUL CONECTA": (0, 110, 215), "PASSAREDO": (230, 160, 0),
        "VOEPASS": (230, 160, 0), "FAB": (60, 140, 60),
    }
    FLIGHT_SKY = (0, 0, 0)

    @staticmethod
    def _flight_icon(is_heli: bool, size: int, color=(255, 255, 255)):
        """Top view of an airplane (or helicopter) pointing up, on a transparent square."""
        s = 256
        icon = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = ImageDraw.Draw(icon)
        c = s // 2
        if is_heli:
            d.ellipse([c - 34, c - 62, c + 34, c + 30], fill=color)                    # cabin
            d.rectangle([c - 9, c + 20, c + 9, c + 112], fill=color)                    # tail boom
            d.rectangle([c - 34, c + 96, c + 34, c + 110], fill=color)                  # tail stabilizer
            for ang in (45, 135):                                                        # main rotor
                a = math.radians(ang)
                dx, dy = math.cos(a) * 118, math.sin(a) * 118
                d.line([c - dx, c - 16 - dy, c + dx, c - 16 + dy], fill=color, width=14)
            d.ellipse([c - 16, c - 32, c + 16, c], fill=color)
        else:
            d.rounded_rectangle([c - 17, c - 118, c + 17, c + 104], radius=17, fill=color)  # fuselage
            d.polygon([(c - 12, c - 30), (c - 124, c + 24), (c - 124, c + 44), (c - 12, c + 18),
                       (c + 12, c + 18), (c + 124, c + 44), (c + 124, c + 24), (c + 12, c - 30)], fill=color)  # wings
            d.polygon([(c - 10, c + 70), (c - 52, c + 100), (c - 52, c + 114), (c - 10, c + 98),
                       (c + 10, c + 98), (c + 52, c + 114), (c + 52, c + 100), (c + 10, c + 70)], fill=color)  # tail
        return icon.resize((size, size), Image.LANCZOS)

    def _paste_rotated_icon(self, img, cx, cy, is_heli, size, angle, color=(255, 255, 255)):
        icon = self._flight_icon(is_heli, size, color)
        if angle:
            icon = icon.rotate(-angle, resample=Image.BICUBIC)  # PIL rotates counter-clockwise
        img.paste(icon, (int(cx - size / 2), int(cy - size / 2)), icon)

    @staticmethod
    def _fit_font(draw, text, max_w, size, min_size=14):
        while size > min_size:
            font = load_font(size)
            if draw.textlength(strip_accents(text), font=font) <= max_w:
                return font
            size -= 2
        return load_font(min_size)

    @staticmethod
    def _draw_centered(draw, y, text, font, fill=(255, 255, 255), cx=98):
        text = strip_accents(text)
        draw.text((cx - draw.textlength(text, font=font) / 2, y), text, fill=fill, font=font)

    @staticmethod
    def _draw_vertical_arrow(draw, x, y, up: bool, color, h=12):
        if up:
            draw.polygon([(x, y), (x - h * 0.6, y + h), (x + h * 0.6, y + h)], fill=color)
        else:
            draw.polygon([(x, y + h), (x - h * 0.6, y), (x + h * 0.6, y)], fill=color)

    @staticmethod
    def _fmt_km(km: float) -> str:
        return f"{km:.1f}".replace(".", ",") + " km" if km < 10 else f"{km:.0f} km"

    def _draw_flight_dots(self, draw, idx, total, y=184):
        if total <= 1:
            return
        shown = min(total, 7)
        gap = 12
        x0 = 98 - (shown - 1) * gap / 2
        for i in range(shown):
            r = 3.5 if i == idx % shown else 2.5
            fill = (255, 255, 255) if i == idx % shown else (110, 120, 140)
            draw.ellipse([x0 + i * gap - r, y - r, x0 + i * gap + r, y + r], fill=fill)

    FLIGHT_PROJECTION_SECONDS = 120  # length of the dashed "where it is going" line

    @staticmethod
    def _draw_clipped_line(draw, p0, p1, center, radius, fill, width=2, dash=None):
        """Draws p0->p1 only where it lies inside the circle, optionally dashed (on_px, off_px)."""
        (x0, y0), (x1, y1) = p0, p1
        length = math.hypot(x1 - x0, y1 - y0)
        steps = max(1, int(length / 1.5))
        run = []
        period = sum(dash) if dash else 0

        def flush():
            if len(run) >= 2:
                draw.line(run, fill=fill, width=width)
            run.clear()

        for i in range(steps + 1):
            t = i / steps
            x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
            inside = math.hypot(x - center[0], y - center[1]) <= radius
            on = not dash or (t * length) % period < dash[0]
            if inside and on:
                run.append((x, y))
            else:
                flush()
        flush()

    def render_flight_button(self, flight: dict, page: int, idx: int = 0, total: int = 1,
                             facing: float = 0.0, max_distance_km: float = 5.0):
        """
        Renders one 196x196 flight screen.
        page 0: who it is (airline/flight number or registration, aircraft type, route)
        page 1: where it is (mini radar oriented to the direction the deck faces, distance, altitude, speed)
        """
        w = h = 196
        emergency = flight.get("emergency")
        img = Image.new("RGB", (w, h), (90, 0, 0) if emergency else self.FLIGHT_SKY)
        draw = ImageDraw.Draw(img)
        white, grey = (255, 255, 255), (170, 182, 200)
        is_heli = flight.get("is_heli")

        airline = flight.get("airline") or (flight.get("airline_code") if flight.get("is_airline") else None)
        title = airline or ("HELICÓPTERO" if is_heli else "AERONAVE")
        accent = self.FLIGHT_AIRLINE_COLORS.get(airline or "", (70, 90, 120))
        main = flight.get("flight_number") or flight.get("registration") or flight.get("callsign") or flight.get("hex", "").upper()

        if page == 0:
            if emergency:
                title, accent = f"EMERG. {flight.get('squawk', '')}".strip(), (220, 30, 30)
            draw.rectangle([0, 0, w, 40], fill=accent)
            self._draw_centered(draw, 8, title, self._fit_font(draw, title, 184, 26), white)

            self._draw_centered(draw, 50, main, self._fit_font(draw, main, 184, 46), white)

            type_code = flight.get("type") or "?"
            font_t = load_font(22)
            tw = draw.textlength(type_code, font=font_t)
            x0 = 98 - (tw + 30) / 2
            self._paste_rotated_icon(img, x0 + 11, 117, is_heli, 24, 45 if not is_heli else 0, grey)
            draw.text((x0 + 30, 105), type_code, fill=grey, font=font_t)

            route = flight.get("route") or {}
            if route.get("origin") and route.get("destination"):
                font_r = load_font(28)
                o, d_ = route["origin"], route["destination"]
                ow, dw = draw.textlength(o, font=font_r), draw.textlength(d_, font=font_r)
                gap = 34
                x = 98 - (ow + gap + dw) / 2
                draw.text((x, 138), o, fill=white, font=font_r)
                ax = x + ow + 6
                draw.line([ax, 153, ax + gap - 14, 153], fill=white, width=3)
                draw.polygon([(ax + gap - 12, 153), (ax + gap - 20, 147), (ax + gap - 20, 159)], fill=white)
                draw.text((x + ow + gap, 138), d_, fill=white, font=font_r)
            else:
                sub = flight.get("registration") if flight.get("flight_number") else flight.get("callsign")
                if sub and sub.replace("-", "") != main.replace("-", ""):
                    self._draw_centered(draw, 140, sub, load_font(24), white)
        else:
            # slim bar with the same airline color + who it is, linking this screen to the first one
            tag = f"{airline} {main}" if airline else ("HELI " if is_heli else "") + main
            if emergency:
                accent = (220, 30, 30)
            draw.rectangle([0, 0, w, 24], fill=accent)
            self._draw_centered(draw, 3, tag, self._fit_font(draw, tag, 184, 18, min_size=12), white)

            dist = flight.get("distance_km", 0.0)
            bearing = flight.get("bearing", 0.0)
            top = f"{self._fmt_km(dist)}  {compass_point_pt(bearing)}"
            self._draw_centered(draw, 28, top, self._fit_font(draw, top, 184, 22), white)

            # mini radar: center = you, up = direction the deck faces
            cx, cy, r = 98, 97, 40
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(60, 80, 110), width=2)
            draw.ellipse([cx - r / 2, cy - r / 2, cx + r / 2, cy + r / 2], outline=(40, 56, 80), width=1)
            draw.polygon([(cx, cy - r - 2), (cx - 6, cy - r + 8), (cx + 6, cy - r + 8)], fill=(110, 130, 160))  # "ahead" tick
            # north marker on the ring
            na = math.radians(-facing)
            nx, ny = cx + math.sin(na) * r, cy - math.cos(na) * r
            font_n = load_font(13)
            draw.ellipse([nx - 8, ny - 8, nx + 8, ny + 8], fill=self.FLIGHT_SKY if not emergency else (90, 0, 0), outline=(110, 130, 160))
            draw.text((nx - draw.textlength("N", font=font_n) / 2, ny - 8), "N", fill=(200, 210, 230), font=font_n)
            draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=(80, 200, 120))  # you
            scale = (r - 4) / (max_distance_km or 1.0)  # px per km

            def to_px(d_km, brg):
                a = math.radians(brg - facing)
                return cx + math.sin(a) * d_km * scale, cy - math.cos(a) * d_km * scale

            px, py = to_px(dist, bearing)
            bg = (90, 0, 0) if emergency else self.FLIGHT_SKY
            trail_color = (255, 215, 64)
            # where it has been: solid line fading out towards the oldest point
            pts = [to_px(d_, b_) for d_, b_ in (flight.get("trail") or [])] + [(px, py)]
            n = len(pts) - 1
            for i in range(n):
                k = 0.3 + 0.6 * (i + 1) / n
                col = tuple(int(bg[c] + (trail_color[c] - bg[c]) * k) for c in range(3))
                self._draw_clipped_line(draw, pts[i], pts[i + 1], (cx, cy), r - 1, col, 3)
            # where it is going: dashed line, PROJECTION_SECONDS ahead at the current track and speed
            track = flight.get("track")
            spd = flight.get("speed_kmh")
            if track is not None and spd:
                ahead_km = spd * self.FLIGHT_PROJECTION_SECONDS / 3600.0
                a = math.radians(track - facing)
                ux, uy = math.sin(a), -math.cos(a)
                start = (px + ux * 12, py + uy * 12)  # begin past the nose of the icon
                end = (px + ux * (12 + ahead_km * scale), py + uy * (12 + ahead_km * scale))
                self._draw_clipped_line(draw, start, end, (cx, cy), r - 1, (230, 235, 245), 2, dash=(4, 4))
            heading = ((track if track is not None else bearing) - facing) % 360
            self._paste_rotated_icon(img, px, py, is_heli, 24, heading if not is_heli else 0, (255, 215, 64))

            # altitude (with climb/descent arrow) and speed
            font_b = load_font(22)
            alt = flight.get("altitude_m")
            alt_txt = "SOLO" if flight.get("on_ground") else (f"{int(round(alt / 10.0) * 10):,} m".replace(",", ".") if alt is not None else "-- m")
            spd = flight.get("speed_kmh")
            spd_txt = f"{int(round(spd))} km/h" if spd is not None else ""
            vr = flight.get("vertical_rate") or 0
            arrow = abs(vr) >= 300
            aw = draw.textlength(alt_txt, font=font_b) + (16 if arrow else 0)
            x = 98 - aw / 2
            draw.text((x, 143), alt_txt, fill=white, font=font_b)
            if arrow:
                self._draw_vertical_arrow(draw, x + aw - 6, 149, vr > 0, (80, 200, 120) if vr > 0 else (255, 160, 60))
            if spd_txt:
                self._draw_centered(draw, 168, spd_txt, load_font(15), grey)

        self._draw_flight_dots(draw, idx, total, y=190 if page == 1 else 184)
        return img

    def render_flight_idle(self, label: str = "Radar", status: str = "SEM VOOS"):
        """Idle screen: a big airplane drawing when nothing is inside the radius."""
        w = h = 196
        img = Image.new("RGB", (w, h), self.FLIGHT_SKY)
        draw = ImageDraw.Draw(img)
        self._paste_rotated_icon(img, 98, 86, False, 88, 45, (235, 240, 250))
        font_l = load_font(self.font_size_label)
        self._draw_centered(draw, self.margin_label, label, font_l)
        font_s = self._fit_font(draw, status, 184, min(self.font_size_status, 24))
        color = (235, 125, 125) if status == "OFFLINE" else (255, 255, 255)
        self._draw_centered(draw, h - 56, status, font_s, color)   # kept clear of the key bezel
        return img

    def render_temp_grid(self, label: str, sensors: list) -> Image.Image:
        """
        One 196x196 key showing several temperature sensors as a 2x2 grid.
        sensors: list of {"name", "temperature", "humidity", "offline": bool, "trend": +1/-1/0/None}
        (up to 4). Temperature is colored by get_color_for_temp; offline sensors show OFFLINE instead of a value.
        """
        w = h = 196
        bg = (0, 0, 0)
        img = Image.new("RGB", (w, h), bg)
        draw = ImageDraw.Draw(img)
        grey = (255, 255, 255)   # pure white: grey makes the small fonts blurry on this low-res screen
        font_name = load_font(17)
        font_hum = load_font(17)
        top = 0
        if label:
            self._draw_centered(draw, 3, label, load_font(18), (255, 255, 255))
            top = 24
        sensors = (sensors or [])[:4]
        rows = 2 if len(sensors) > 2 else 1
        cell_w, cell_h = w // 2, (h - top) // rows
        for i, s in enumerate(sensors):
            cx0 = (i % 2) * cell_w
            cy0 = top + (i // 2) * cell_h
            cx = cx0 + cell_w // 2
            temp, hum, trend = s.get("temperature"), s.get("humidity"), s.get("trend")
            self._draw_centered(draw, cy0 + 7, s.get("name", ""), font_name, grey, cx=cx)
            if s.get("offline"):
                self._draw_centered(draw, cy0 + cell_h // 2 - 8, "OFFLINE", load_font(20), (235, 125, 125), cx=cx)
                continue
            if temp is None:
                self._draw_centered(draw, cy0 + cell_h // 2 - 14, "--", load_font(34), (255, 255, 255), cx=cx)
                continue
            color = get_color_for_temp(temp)
            # Pure blue (24 °C in the shared scale) is unreadable on a dark cell: lift it toward white.
            color = tuple(int(c + (255 - c) * 0.45) for c in color)
            txt = f"{temp:.1f}"
            font_t = self._fit_font(draw, txt, cell_w - 22, 36, min_size=20)
            tw = draw.textlength(txt, font=font_t)
            ty = cy0 + cell_h // 2 - 20
            draw.text((cx - tw / 2 - 5, ty), txt, fill=color, font=font_t)
            draw.text((cx + tw / 2 - 3, ty + 1), "°C", fill=color, font=load_font(15))
            # Bottom row: humidity + trend arrow (orange = warming, cyan = cooling, none = steady/unknown)
            hum_txt = f"{int(round(hum))}%" if hum is not None else ""
            arrow_w = 16 if trend else 0
            gap = 6 if (hum_txt and trend) else 0
            total_w = (draw.textlength(hum_txt, font=font_hum) if hum_txt else 0) + gap + arrow_w
            x = cx - total_w / 2
            by = cy0 + cell_h - 28
            if hum_txt:
                draw.text((x, by), hum_txt, fill=(120, 200, 255), font=font_hum)
                x += draw.textlength(hum_txt, font=font_hum) + gap
            if trend:
                self._draw_vertical_arrow(draw, x + 8, by + 3, trend > 0, (255, 150, 60) if trend > 0 else (90, 200, 255), h=15)
        return img

    WEEKDAYS_FULL_PT = ["SEGUNDA-FEIRA", "TERÇA-FEIRA", "QUARTA-FEIRA", "QUINTA-FEIRA", "SEXTA-FEIRA", "SÁBADO", "DOMINGO"]
    MONTHS_PT = ["JAN", "FEV", "MAR", "ABR", "MAI", "JUN", "JUL", "AGO", "SET", "OUT", "NOV", "DEZ"]

    def render_clock_date(self, now: datetime, label: str = "") -> Image.Image:
        """One 196x196 key with the weekday, a big HH:MM and the date (Portuguese names)."""
        w = h = 196
        img = Image.new("RGB", (w, h), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        accent = (120, 190, 255) if now.weekday() < 5 else (255, 170, 90)   # weekend in orange
        self._draw_centered(draw, 14, self.WEEKDAYS_FULL_PT[now.weekday()], self._fit_font(draw, self.WEEKDAYS_FULL_PT[now.weekday()], 180, 22, min_size=14), accent)
        time_txt = now.strftime("%H:%M")
        font_t = self._fit_font(draw, time_txt, 184, 80, min_size=40)
        tw = draw.textlength(time_txt, font=font_t)
        draw.text(((w - tw) / 2, 48), time_txt, fill=(245, 248, 252), font=font_t)
        draw.line([(48, 138), (w - 48, 138)], fill=(50, 58, 74), width=2)
        date_txt = f"{now.day:02d} {self.MONTHS_PT[now.month - 1]} {now.year}"
        self._draw_centered(draw, 150, date_txt, self._fit_font(draw, date_txt, 180, 26, min_size=16), (255, 255, 255))
        return img

    @staticmethod
    def _rounded_square_path(cx: float, cy: float, a: float, r: float, steps: int = 14) -> list:
        """Points of a rounded square outline (half-size a, corner radius r), clockwise from the top center."""
        pts = [(cx, cy - a)]
        corners = [(cx + a - r, cy - a + r, -90), (cx + a - r, cy + a - r, 0),
                   (cx - a + r, cy + a - r, 90), (cx - a + r, cy - a + r, 180)]
        for ccx, ccy, start in corners:
            for k in range(steps + 1):
                ang = math.radians(start + 90.0 * k / steps)
                pts.append((ccx + r * math.cos(ang), ccy + r * math.sin(ang)))
        pts.append((cx, cy - a))
        return pts

    @staticmethod
    def _path_prefix(pts: list, frac: float) -> list:
        """The first `frac` (0..1) of a polyline, measured by length."""
        lens = [math.dist(pts[k], pts[k + 1]) for k in range(len(pts) - 1)]
        target = sum(lens) * max(0.0, min(1.0, frac))
        out, acc = [pts[0]], 0.0
        for k, seg in enumerate(lens):
            if acc + seg >= target:
                t = (target - acc) / seg if seg else 0
                out.append((pts[k][0] + (pts[k + 1][0] - pts[k][0]) * t, pts[k][1] + (pts[k + 1][1] - pts[k][1]) * t))
                return out
            acc += seg
            out.append(pts[k + 1])
        return out

    def render_time_progress(self, now: datetime) -> Image.Image:
        """
        One 196x196 key with four concentric rounded squares (rings), each completing clockwise from the top:
        day of the year (outer, cyan), day of the month (lime), hour of the day (amber) and
        minute of the hour (inner, magenta). The center shows HH:MM and the day of the month (in the ring's color).
        """
        k = 4                                   # supersampling for smooth strokes
        size = 196 * k
        img = Image.new("RGB", (size, size), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        year_days = 366 if calendar.isleap(now.year) else 365
        month_days = calendar.monthrange(now.year, now.month)[1]
        day_frac = (now.hour * 60 + now.minute) / 1440.0
        rings = [  # (color, progress)
            ((40, 200, 235), (now.timetuple().tm_yday - 1 + day_frac) / year_days),
            ((150, 225, 70), (now.day - 1 + day_frac) / month_days),
            ((255, 205, 50), day_frac),
            ((255, 70, 150), now.minute / 60.0),
        ]
        width, step, c = 4, 7, 98
        radii = [24, 18, 12, 7]
        for n, (color, prog) in enumerate(rings):
            a = 68 - n * step
            pts = [(x * k, y * k) for x, y in self._rounded_square_path(c, c, a, radii[n])]
            draw.line(pts, fill=tuple(int(v * 0.2) for v in color), width=width * k, joint="curve")
            done = self._path_prefix(pts, prog)
            if len(done) > 1:
                draw.line(done, fill=color, width=width * k, joint="curve")
                for ex, ey in (done[0], done[-1]):   # round caps
                    rr = width * k / 2
                    draw.ellipse([ex - rr, ey - rr, ex + rr, ey + rr], fill=color)
        img = img.resize((196, 196), Image.LANCZOS)
        draw = ImageDraw.Draw(img)
        time_txt = now.strftime("%H:%M")
        font_t = self._fit_font(draw, time_txt, 78, 28, min_size=18)
        self._draw_centered(draw, 64, time_txt, font_t, (245, 248, 252))
        day_txt = f"{now.day}"
        font_d = self._fit_font(draw, day_txt, 68, 32, min_size=20)
        self._draw_centered(draw, 97, day_txt, font_d, rings[1][0])   # same color as the day-of-month ring
        return img

    WEEKDAYS_SHORT_PT = ["SEG", "TER", "QUA", "QUI", "SEX", "SÁB", "DOM"]

    def render_time_bars(self, now: datetime) -> Image.Image:
        """
        One 196x196 key with five vertical bars filling from the bottom. Each letter names what a FULL bar
        represents: h (the minutes fill an hour), d (the hours fill a day), s (the weekdays fill a week),
        m (the days fill a month) and a (the months fill a year).
        Thin divisions mark minute/15, noon, weekday, month week and year month. Below them: HH:MM on the left, day of the month over the weekday on the right.
        """
        k = 4
        W = 196 * k
        img = Image.new("RGB", (W, W), (0, 0, 0))
        year_days = 366 if calendar.isleap(now.year) else 365
        month_days = calendar.monthrange(now.year, now.month)[1]
        day_frac = (now.hour * 60 + now.minute) / 1440.0
        # Weekday colors: a different shade of orange per day Mon-Fri (light -> deep), turquoise blues on Saturday and Sunday.
        # On the S bar each day's segment is painted in its own color.
        wd_colors = [(255, 190, 70), (255, 160, 45), (255, 130, 30), (240, 100, 30), (220, 70, 40), (0, 215, 205), (0, 150, 175)]
        wd_color = wd_colors[now.weekday()]
        # Month bar: one shade of green per week (days 1-7, 8-14, ... and the remaining days).
        week_colors = [(200, 245, 100), (150, 228, 70), (100, 210, 75), (50, 190, 90), (30, 175, 125)]
        week_color = week_colors[(now.day - 1) // 7]
        # Year bar: a slightly different purple every 3 months.
        quarter_colors = [(215, 165, 255), (175, 115, 255), (135, 80, 240), (100, 55, 205)]
        year_starts = [sum(calendar.monthrange(now.year, m)[1] for m in range(1, mm)) / year_days for mm in range(1, 13)]
        bars = [  # (letter, color, progress)
            ("h", (70, 140, 255), now.minute / 60.0),
            ("d", (255, 205, 50), day_frac),
            ("s", (255, 130, 60), (now.weekday() + day_frac) / 7.0),
            ("m", week_color, (now.day - 1 + day_frac) / month_days),
            ("a", (160, 110, 255), (now.timetuple().tm_yday - 1 + day_frac) / year_days),
        ]
        bar_w, gap, top, bar_h = 28, 9, 10, 104
        x0 = (196 - (5 * bar_w + 4 * gap)) // 2
        for n, (letter, color, prog) in enumerate(bars):
            x = x0 + n * (bar_w + gap)
            track = Image.new("L", (W, W), 0)
            ImageDraw.Draw(track).rounded_rectangle([x * k, top * k, (x + bar_w) * k - 1, (top + bar_h) * k - 1], radius=0, fill=255)
            fill_h = bar_h * max(0.0, min(1.0, prog))
            region = Image.new("L", (W, W), 0)
            if fill_h > 0:
                ImageDraw.Draw(region).rectangle([x * k, int((top + bar_h - fill_h) * k), (x + bar_w) * k, (top + bar_h) * k], fill=255)
            filled = ImageChops.multiply(track, region)
            if letter == "s":
                segs = [(wd_colors[i], i / 7.0, (i + 1) / 7.0) for i in range(7)]
            elif letter == "m":
                edges = [d / month_days for d in range(0, month_days, 7)] + [1.0]
                segs = [(week_colors[i], edges[i], edges[i + 1]) for i in range(len(edges) - 1)]
            elif letter == "a":
                edges = year_starts[::3] + [1.0]
                segs = [(quarter_colors[i], edges[i], edges[i + 1]) for i in range(4)]
            else:
                segs = [(color, 0.0, 1.0)]
            for seg_color, f0, f1 in segs:
                band = Image.new("L", (W, W), 0)
                ImageDraw.Draw(band).rectangle([0, int((top + bar_h * (1 - f1)) * k), W, int((top + bar_h * (1 - f0)) * k)], fill=255)
                img.paste(Image.new("RGB", (W, W), tuple(int(c * 0.2) for c in seg_color)), (0, 0), ImageChops.multiply(track, band))
                img.paste(Image.new("RGB", (W, W), seg_color), (0, 0), ImageChops.multiply(filled, band))
        # Micro divisions (thin gaps in the background color): minute every 15, day only at noon, week every day,
        # month every 7 days, year every month (wider at mid-year).
        ticks = [
            [q / 4 for q in range(1, 4)],
            [0.5],
            [d / 7 for d in range(1, 7)],
            [d / month_days for d in range(7, month_days, 7)],
            year_starts[1:],
        ]
        tick_draw = ImageDraw.Draw(img)
        for n, fracs in enumerate(ticks):
            x = x0 + n * (bar_w + gap)
            for f in fracs:
                y = int((top + bar_h * (1 - f)) * k)
                half = 10 if (n == 4 and f == year_starts[6]) else 2   # wider gap at mid-year
                tick_draw.rectangle([x * k, y - half, (x + bar_w) * k, y + half], fill=(0, 0, 0))
        img = img.resize((196, 196), Image.LANCZOS)
        draw = ImageDraw.Draw(img)
        font_l = load_font(17)
        # Black initial of each weekday inside its segment of the S bar (visible only on the filled part).
        font_i = load_font(14)
        sx = x0 + 2 * (bar_w + gap) + bar_w / 2
        for i, ch in enumerate("STQQSSD"):
            cy = top + bar_h * (1 - (i + 0.5) / 7.0)
            bb = draw.textbbox((0, 0), ch, font=font_i)
            draw.text((sx - (bb[0] + bb[2]) / 2, cy - (bb[1] + bb[3]) / 2), ch, fill=(0, 0, 0), font=font_i)
        for n, (letter, color, _) in enumerate(bars):
            cx = x0 + n * (bar_w + gap) + bar_w / 2
            letter = letter.upper()
            lw = draw.textlength(letter, font=font_l)
            draw.text((cx - lw / 2, top + bar_h + 3), letter, fill=color, font=font_l)
        time_txt = now.strftime("%H:%M")
        font_t = self._fit_font(draw, time_txt, 104, 40, min_size=20)
        wd = self.WEEKDAYS_SHORT_PT[now.weekday()]
        day_txt = f"{now.day:02d}"
        font_w = load_font(17)
        font_d = load_font(28)
        # Clock + (day over weekday) are centered together horizontally.
        time_w = draw.textlength(time_txt, font=font_t)
        col_w = max(draw.textlength(wd, font=font_w), draw.textlength(day_txt, font=font_d))
        gap_x = 20
        start = (196 - (time_w + gap_x + col_w)) / 2
        draw.text((start, 131), time_txt, fill=(245, 248, 252), font=font_t)
        col_cx = start + time_w + gap_x + col_w / 2
        draw.text((col_cx - draw.textlength(day_txt, font=font_d) / 2, 130), day_txt, fill=week_color, font=font_d)   # same color as the current week segment of the month bar
        draw.text((col_cx - draw.textlength(wd, font=font_w) / 2, 156), wd, fill=wd_color, font=font_w)
        return img

    @staticmethod
    def _fmt_rate(value: float) -> str:
        """Brazilian number format: 5,71 / 6,20 / 412,3 mil."""
        if value >= 100000:
            return f"{value / 1000:.1f}".replace(".", ",") + "k"
        if value >= 1000:
            return f"{value:,.0f}".replace(",", ".")
        return f"{value:.2f}".replace(".", ",")

    def render_rates(self, label: str, rows: list, offline: bool = False) -> Image.Image:
        """
        One 196x196 key with up to 3 quote rows.
        rows: list of {"name": "USD", "bid": float|None, "pct": float|None}. offline dims the values
        and replaces the title with a red OFFLINE.
        """
        w = h = 196
        img = Image.new("RGB", (w, h), (0, 0, 0))
        draw = ImageDraw.Draw(img)
        if offline:
            self._draw_centered(draw, 3, "OFFLINE", load_font(18), (235, 125, 125))
        elif label:
            self._draw_centered(draw, 3, label, load_font(18), (255, 255, 255))
        top = 26
        rows = (rows or [])[:3]
        bottom = 16   # extra margin: the key bezel hides the bottom edge
        row_h = (h - top - bottom) // max(1, len(rows)) if rows else 0
        font_name = load_font(20)
        font_pct = load_font(15)
        dim = 1.0   # OFFLINE is signaled by the red title; dimmed (grey) text would blur
        up_c, down_c = (80, 200, 120), (235, 100, 100)
        cx_val = 128   # values are centered in the area right of the name/variation column
        for i, r in enumerate(rows):
            y0 = top + i * row_h
            draw.text((12, y0 + 3), r.get("name", ""), fill=(255, 255, 255), font=font_name)
            bid, pct = r.get("bid"), r.get("pct")
            if bid is None:
                draw.text((w - 12 - draw.textlength("--", font=font_name), y0 + row_h // 2 - 10), "--", fill=(255, 255, 255), font=font_name)
                continue
            txt = self._fmt_rate(bid)
            font_v = self._fit_font(draw, txt, 112, 30, min_size=18)
            col = tuple(int(c * dim) for c in (245, 248, 252))
            draw.text((cx_val - draw.textlength(txt, font=font_v) / 2, y0 + (row_h - 30) // 2 - 3), txt, fill=col, font=font_v)
            if pct is not None:
                c = tuple(int(x * dim) for x in (up_c if pct >= 0 else down_c))
                ptxt = f"{abs(pct):.2f}%".replace(".", ",")
                self._draw_vertical_arrow(draw, 18, y0 + row_h - 22, pct >= 0, c, h=10)
                draw.text((27, y0 + row_h - 25), ptxt, fill=c, font=font_pct)
        return img

    def render_calendar(self, label: str, event: dict, now: datetime, offline: bool = False, soon_minutes: float = 15, color: str = None,
                        idx: int = 0, total: int = 1) -> Image.Image:
        """
        One 196x196 key with an event: calendar band, event name (up to 3 lines), start time and countdown.
        event: {"title": str, "start": timestamp, "end": timestamp} or None. The countdown turns yellow
        under 1 h and red when the event is about to start; the background is green while it is in progress.
        color: the calendar's color, drawn as a band behind the title.
        idx/total: page dots when the key alternates between several events.
        """
        w = h = 196
        bg, when, countdown, title = (0, 0, 0), "", "", ""
        tomorrow, left = False, 0
        if event:
            start = datetime.fromtimestamp(event["start"], now.tzinfo)
            left = event["start"] - now.timestamp()
            when = start.strftime("%H:%M")
            title = event.get("title", "")
            minutes = max(1, int(-(-left // 60)))
            tomorrow = start.date() > now.date()
            if left <= 0:
                bg, countdown = (20, 100, 55), "AGORA"
            else:
                if minutes < 60:
                    countdown = f"em {minutes} min"
                elif left <= 6 * 3600:   # further away than that: no countdown
                    hours = int(left // 3600) or 1
                    countdown = f"em {hours} hora{'s' if hours > 1 else ''}"
        img = Image.new("RGB", (w, h), bg)
        draw = ImageDraw.Draw(img)
        if offline:
            self._draw_centered(draw, 3, "OFFLINE", load_font(18), (235, 125, 125))
        else:
            if color and event:
                draw.rectangle((0, 0, w, 25), fill=color)
            if label:
                self._draw_centered(draw, 3, label, self._fit_font(draw, label, w - 16, 18))
        if not event:
            self._draw_centered(draw, 78, "SEM" if not offline else "--", load_font(30))
            if not offline:
                self._draw_centered(draw, 112, "EVENTOS", load_font(30))
            return img
        # Up to 3 lines of the event name; what does not fit ends with "..."
        font = load_font(26)
        width = lambda t: draw.textlength(strip_accents(t), font=font)
        lines, words = [], title.split()
        while words and len(lines) < 3:
            line = words.pop(0)
            while words and width(f"{line} {words[0]}") <= w - 12:
                line = f"{line} {words.pop(0)}"
            if width(line) > w - 12 or (len(lines) == 2 and words):
                while line and width(line + "...") > w - 12:
                    line = line[:-1]
                line = line.rstrip() + "..."
            lines.append(line)
        top = 31 + (3 - len(lines)) * 14   # fewer lines stay centered in the same area
        for i, line in enumerate(lines):
            self._draw_centered(draw, top + i * 28, line, font)
        # The time is always white; the line below it carries the color: red when about to start,
        # yellow under 1 h; "amanhã" is cyan
        col = (245, 248, 252)
        if left > 0:
            if left <= soon_minutes * 60:
                col = (255, 75, 75)
            elif minutes < 60:
                col = (255, 205, 50)
            elif tomorrow:
                countdown, col = "amanhã", (0, 215, 235)
        self._draw_centered(draw, 113, when, load_font(40), (245, 248, 252))
        self._draw_centered(draw, 154, countdown, load_font(22), col)
        # Kept above the bottom edge, which the key bezel hides
        self._draw_flight_dots(draw, idx, total, y=182)
        return img

    def show_button_image(self, index: int, img, sim_name: str = None):
        """Shows an already rendered 196x196 image on a key (or saves it in Simulator Mode)."""
        if self.simulator_mode:
            try:
                img.save(os.path.join(self.output_sim_dir, sim_name or f"button_{index}.png"))
            except Exception as e:
                logging.error(f"DeckManager (SIM): Failed to save button {index} image: {e}")
            return
        self._store_hw_image(index, img)

    def update_button(self, index: int, label: str, device_type: str, is_on: bool, brightness: int = None, icon_path: str = None, text_override: str = None, font_size_label: int = None, font_size_status: int = None, margin_label: int = None, margin_status: int = None, reachable: bool = True, weather_type: str = None, min_temp: float = None, max_temp: float = None, cpu_pct: float = None, mem_pct: float = None, temp_val: float = None, col_labels: tuple = None, center_text: str = None, power_val: float = None, max_power: float = 1000.0):
        """
        Draws the button image using Pillow and pushes it to the D200 key (or saves it in Simulator Mode).
        * index: Button index (0 to 12)
        * label: Label text displayed at the top of the button
        * device_type: 'light', 'plug', or 'widget'
        * is_on: True/False state
        * brightness: Brightness percentage (0-100) for dimmable lights
        * icon_path: Optional path to a base icon PNG
        * text_override: For widgets like clocks to display time directly (e.g., "15:20")
        * reachable: True if the device is connected and responding, False otherwise
        * weather_type: 'clear', 'clouds', 'rain', 'thunderstorm', 'snow', or 'mist'
        * min_temp: Forecastead minimum temperature for gradient calculations
        * max_temp: Forecastead maximum temperature for gradient calculations
        """
        # Validate button index
        if index < 0 or index > 12:
            logging.error(f"DeckManager: Button index out of bounds: {index}")
            return

        # Resolve font sizes with defaults
        if font_size_label is None:
            font_size_label = self.font_size_label
        if font_size_status is None:
            font_size_status = self.font_size_status

        # Resolve margins with defaults
        if margin_label is None:
            margin_label = self.margin_label
        if margin_status is None:
            margin_status = self.margin_status

        # 1. Determine Background Color or Gradient based on State, Reachability, and Device Type
        is_gradient = False
        is_weather_solid = False
        if device_type == "widget" and min_temp is not None and max_temp is not None:
            is_gradient = True
            min_color = get_color_for_temp(min_temp)
            max_color = get_color_for_temp(max_temp)
        elif device_type == "widget" and min_temp is not None:
            is_weather_solid = True
            bg_color = get_color_for_temp(min_temp)
        elif not reachable:
            bg_color = (0, 0, 0)          # Black for disconnected
        elif device_type == "widget":
            bg_color = (0, 0, 0)          # Black for clock/widgets
        elif is_on:
            bg_color = (0, 70, 0)         # Dark Green for ON state
        else:
            bg_color = (70, 0, 0)         # Dark Red for OFF state

        fg_color = (255, 255, 255)        # Always white for text, icons, and drawings

        # 2. Create a blank 196x196 image with the determined background color/gradient
        width, height = 196, 196
        if is_gradient:
            img = Image.new("RGB", (width, height))
            draw = ImageDraw.Draw(img)
            # Render horizontal gradient from left to right
            for x in range(width):
                factor = x / (width - 1)
                r = int(round(min_color[0] + (max_color[0] - min_color[0]) * factor))
                g = int(round(min_color[1] + (max_color[1] - min_color[1]) * factor))
                b = int(round(min_color[2] + (max_color[2] - min_color[2]) * factor))
                draw.line([(x, 0), (x, height)], fill=(r, g, b))
        else:
            img = Image.new("RGB", (width, height), color=bg_color)
            draw = ImageDraw.Draw(img)

        if is_gradient or is_weather_solid:
            # To ensure high contrast & elegant design, draw a translucent dark card container in the center
            try:
                overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
                overlay_draw = ImageDraw.Draw(overlay)
                overlay_draw.rounded_rectangle([12, 12, 184, 184], radius=16, fill=(0, 0, 0, 100))
                img.paste(overlay, (0, 0), overlay)
            except AttributeError:
                # Fallback if rounded_rectangle is not supported in the PIL version
                overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
                overlay_draw = ImageDraw.Draw(overlay)
                overlay_draw.rectangle([12, 12, 184, 184], fill=(0, 0, 0, 100))
                img.paste(overlay, (0, 0), overlay)

        # Render left-side vertical power bar if power_val is provided
        if power_val is not None:
            max_p = max_power if (max_power and max_power > 0) else 1000.0
            power_pct = min(100.0, max(0.0, (float(power_val) / float(max_p)) * 100.0))
            
            bar_x = 16
            bar_w = 12
            bar_top_y = 20
            bar_height = 156
            
            # Dark background track
            draw.rectangle([bar_x, bar_top_y, bar_x + bar_w, bar_top_y + bar_height], fill=(40, 40, 40))
            
            # Fill vertical bar from bottom-up using get_scale_color(power_pct)
            fill_h = int((power_pct / 100.0) * bar_height)
            if fill_h > 0:
                bar_color = get_scale_color(power_pct)
                fill_top_y = bar_top_y + bar_height - fill_h
                draw.rectangle([bar_x, fill_top_y, bar_x + bar_w, bar_top_y + bar_height], fill=bar_color)

        # 3. Render base icon (or default geometric symbol)
        icon_drawn = False
        if icon_path:
            # TODO(security): Validate icon_path to prevent Directory Traversal
            # Ensure it is treated as a safe path relative to project assets
            clean_icon_path = os.path.normpath(icon_path)
            if not clean_icon_path.startswith("..") and os.path.exists(clean_icon_path):
                try:
                    icon_img = Image.open(clean_icon_path).convert("RGBA")
                    # Scale down the icon beautifully to fit in center (90x90)
                    icon_img = icon_img.resize((80, 80), Image.Resampling.LANCZOS)
                    
                    # Convert the icon to always white (texts and icons are always white)
                    # By extracting alpha channel and building a solid white image with that alpha
                    if "A" in icon_img.mode:
                        r, g, b, a = icon_img.split()
                    else:
                        a = icon_img.convert("L")
                    white_channel = Image.new("L", icon_img.size, 255)
                    icon_img = Image.merge("RGBA", (white_channel, white_channel, white_channel, a))
                    
                    # Paste in the center
                    paste_x = (width - 80) // 2
                    paste_y = (height - 80) // 2 - 10 # Nudge slightly up
                    img.paste(icon_img, (paste_x, paste_y), icon_img)
                    icon_drawn = True
                except Exception as e:
                    logging.warning(f"DeckManager: Failed to render icon {icon_path}: {e}")

        # Fallback geometric shapes if no icon drawn
        if not icon_drawn:
            center_x, center_y = width // 2, height // 2 - 10
            r = 30
        # Render center text (large font, e.g. for temperature display) if provided
        if center_text:
            font_center = load_font(44)
            c_text_w = draw.textlength(center_text, font=font_center)
            stroke_w = 1 if (is_gradient or is_weather_solid) else 0
            stroke_f = (0, 0, 0) if (is_gradient or is_weather_solid) else None
            draw.text(((width - c_text_w) // 2, (height - 44) // 2 - 5), center_text, fill=fg_color, font=font_center, stroke_width=stroke_w, stroke_fill=stroke_f)

        # Fallback geometric shapes if no icon image was loaded
        if not icon_drawn and not center_text and (cpu_pct is None and mem_pct is None and temp_val is None):
            # Resolve the geometric shape to draw:
            # Check if icon_path is a known shape keyword, otherwise default to device_type
            shape_type = device_type
            if icon_path in ("light", "plug", "ceiling", "lamp", "3dprinter", "clock", "pc_monitor", "cpu", "gpu", "ram", "disk", "thermometer"):
                shape_type = icon_path

            center_x, center_y = width // 2, height // 2 - 10
            r = 30
            if shape_type == "thermometer":
                # High-contrast elegant thermometer drawing
                # Outer tube outline
                draw.rectangle([center_x - 6, center_y - 25, center_x + 6, center_y + 8], fill=None, outline=fg_color, width=2)
                # Outer tube rounded top cap
                draw.arc([center_x - 6, center_y - 30, center_x + 6, center_y - 20], start=180, end=360, fill=fg_color, width=2)
                # Outer bulb circle at bottom
                draw.ellipse([center_x - 12, center_y + 4, center_x + 12, center_y + 28], fill=None, outline=fg_color, width=2)
                # Inner mercury bulb fill
                draw.ellipse([center_x - 8, center_y + 8, center_x + 8, center_y + 24], fill=fg_color)
                # Inner mercury column
                draw.rectangle([center_x - 3, center_y - 12, center_x + 3, center_y + 12], fill=fg_color)
                # Temperature tick marks on the right side of tube
                draw.line([center_x + 9, center_y - 18, center_x + 14, center_y - 18], fill=fg_color, width=2)
                draw.line([center_x + 9, center_y - 8, center_x + 15, center_y - 8], fill=fg_color, width=2)
                draw.line([center_x + 9, center_y + 2, center_x + 14, center_y + 2], fill=fg_color, width=2)
            elif shape_type == "light":
                # Draw lightbulb outline/circle
                draw.ellipse([center_x - r, center_y - r, center_x + r, center_y + r], fill=None, outline=fg_color, width=3)
                # Small filament
                draw.line([center_x, center_y - 10, center_x, center_y + 10], fill=fg_color, width=3)
            elif shape_type == "ceiling":
                # Modern ceiling light fixture (canopy, stem, dome, and radiating light rays)
                # Ceiling canopy line
                draw.line([center_x - 25, center_y - 25, center_x + 25, center_y - 25], fill=fg_color, width=3)
                # Stem hanging down
                draw.line([center_x, center_y - 25, center_x, center_y - 12], fill=fg_color, width=3)
                # Dome/Half-circle shade
                draw.arc([center_x - 20, center_y - 12, center_x + 20, center_y + 12], start=180, end=360, fill=fg_color, width=3)
                # Close the shade bottom
                draw.line([center_x - 20, center_y, center_x + 20, center_y], fill=fg_color, width=3)
                # Radiating light rays underneath
                draw.line([center_x - 10, center_y + 8, center_x - 15, center_y + 20], fill=fg_color, width=2)
                draw.line([center_x, center_y + 10, center_x, center_y + 24], fill=fg_color, width=2)
                draw.line([center_x + 10, center_y + 8, center_x + 15, center_y + 20], fill=fg_color, width=2)
            elif shape_type == "lamp":
                # Elegant desk lamp/lampshade
                # Trapezoidal shade outline
                draw.line([center_x - 15, center_y - 20, center_x + 15, center_y - 20], fill=fg_color, width=3)
                draw.line([center_x - 25, center_y, center_x + 25, center_y], fill=fg_color, width=3)
                draw.line([center_x - 15, center_y - 20, center_x - 25, center_y], fill=fg_color, width=3)
                draw.line([center_x + 15, center_y - 20, center_x + 25, center_y], fill=fg_color, width=3)
                # Stem
                draw.line([center_x, center_y, center_x, center_y + 22], fill=fg_color, width=3)
                # Base
                draw.line([center_x - 15, center_y + 22, center_x + 15, center_y + 22], fill=fg_color, width=3)
            elif shape_type == "plug":
                # Draw plug rectangular shape
                draw.rectangle([center_x - r + 10, center_y - r + 15, center_x + r - 10, center_y + r - 5], fill=None, outline=fg_color, width=3)
                # Two prongs
                draw.line([center_x - 10, center_y - r, center_x - 10, center_y - r + 15], fill=fg_color, width=3)
                draw.line([center_x + 10, center_y - r, center_x + 10, center_y - r + 15], fill=fg_color, width=3)
            elif shape_type == "3dprinter":
                # Sleek, minimalist 3D printer outline
                # Outer rectangular frame / gantry
                draw.rectangle([center_x - 25, center_y - 25, center_x + 25, center_y + 25], fill=None, outline=fg_color, width=3)
                # Build bed / plate
                draw.line([center_x - 20, center_y + 15, center_x + 20, center_y + 15], fill=fg_color, width=3)
                # X-axis rail/gantry
                draw.line([center_x - 25, center_y - 5, center_x + 25, center_y - 5], fill=fg_color, width=2)
                # Printhead / extruder box
                draw.rectangle([center_x - 5, center_y - 5, center_x + 5, center_y + 3], fill=fg_color)
                # Extruding nozzle tip
                draw.line([center_x, center_y + 3, center_x, center_y + 7], fill=fg_color, width=2)
                # A 3D printed object outline resting on the bed
                draw.rectangle([center_x - 8, center_y + 8, center_x + 8, center_y + 15], fill=None, outline=fg_color, width=2)
            elif shape_type == "pc_monitor":
                # Elegant PC Tower Case
                draw.rectangle([center_x - 18, center_y - 25, center_x + 18, center_y + 25], fill=None, outline=fg_color, width=3)
                draw.rectangle([center_x - 12, center_y - 20, center_x + 12, center_y + 12], fill=None, outline=fg_color, width=2)
                draw.ellipse([center_x + 8, center_y + 18, center_x + 12, center_y + 22], fill=fg_color)
                draw.line([center_x - 12, center_y + 18, center_x + 4, center_y + 18], fill=fg_color, width=2)
            elif shape_type == "cpu":
                # High-tech CPU Microchip outline with pin connectors
                draw.rectangle([center_x - 18, center_y - 18, center_x + 18, center_y + 18], fill=None, outline=fg_color, width=3)
                draw.rectangle([center_x - 8, center_y - 8, center_x + 8, center_y + 8], fill=fg_color)
                for offset in [-12, 0, 12]:
                    draw.line([center_x - 24, center_y + offset, center_x - 18, center_y + offset], fill=fg_color, width=2)
                    draw.line([center_x + 18, center_y + offset, center_x + 24, center_y + offset], fill=fg_color, width=2)
                    draw.line([center_x + offset, center_y - 24, center_x + offset, center_y - 18], fill=fg_color, width=2)
                    draw.line([center_x + offset, center_y + 18, center_x + offset, center_y + 24], fill=fg_color, width=2)
            elif shape_type == "gpu":
                # High-end GPU board with cooler fans and PCIe connector
                draw.rectangle([center_x - 28, center_y - 16, center_x + 28, center_y + 16], fill=None, outline=fg_color, width=3)
                draw.ellipse([center_x - 18, center_y - 10, center_x - 2, center_y + 6], fill=None, outline=fg_color, width=2)
                draw.ellipse([center_x + 2, center_y - 10, center_x + 18, center_y + 6], fill=None, outline=fg_color, width=2)
                draw.line([center_x - 20, center_y + 20, center_x + 20, center_y + 20], fill=fg_color, width=3)
            elif shape_type == "ram":
                # RAM stick memory module with DRAM chips
                draw.rectangle([center_x - 28, center_y - 10, center_x + 28, center_y + 10], fill=None, outline=fg_color, width=3)
                for x_pos in [-20, -8, 4, 16]:
                    draw.rectangle([center_x + x_pos, center_y - 6, center_x + x_pos + 6, center_y + 6], fill=fg_color)
                draw.line([center_x - 28, center_y + 14, center_x + 28, center_y + 14], fill=fg_color, width=2)
            elif shape_type == "disk":
                # Elegant HDD disc platter and actuator arm
                draw.rectangle([center_x - 18, center_y - 24, center_x + 18, center_y + 24], fill=None, outline=fg_color, width=3)
                draw.ellipse([center_x - 14, center_y - 14, center_x + 14, center_y + 14], fill=None, outline=fg_color, width=2)
                draw.ellipse([center_x - 3, center_y - 3, center_x + 3, center_y + 3], fill=fg_color)
                draw.line([center_x + 10, center_y + 15, center_x + 2, center_y + 2], fill=fg_color, width=2)
            elif weather_type:
                self._draw_weather_icon(draw, center_x, center_y, weather_type, fg_color)
            else:
                # Clock dial
                draw.ellipse([center_x - r, center_y - r, center_x + r, center_y + r], fill=None, outline=fg_color, width=3)
                # Hands
                draw.line([center_x, center_y, center_x, center_y - r + 10], fill=fg_color, width=2)
                draw.line([center_x, center_y, center_x + r - 12, center_y], fill=fg_color, width=2)

        # 4. Render Label Text (at the top)
        # Using PIL default font scaled dynamically
        font_label = load_font(font_size_label)
        
        # Determine text stroke for high-contrast on gradients
        stroke_w = 1 if (is_gradient or is_weather_solid) else 0
        stroke_f = (0, 0, 0) if (is_gradient or is_weather_solid) else None

        # Draw label, shrinking a long one so it is not cut at the edges
        font_label = self._fit_font(draw, label, 188, font_size_label)
        label_w = draw.textlength(label, font=font_label)
        draw.text(((width - label_w) // 2, margin_label), label, fill=fg_color, font=font_label, stroke_width=stroke_w, stroke_fill=stroke_f)

        # Render 3 vertical progress bars (CPU, MEM, TEMP) side-by-side if metrics are provided
        if cpu_pct is not None or mem_pct is not None or temp_val is not None:
            l1, l2, l3 = col_labels if (col_labels and len(col_labels) == 3) else ("CPU", "MEM", "TMP")
            columns_data = [
                (l1, cpu_pct, False, "%"),
                (l2, mem_pct, False, "%"),
                (l3, temp_val, True, "°C")
            ]

            # Layout metrics (196x196)
            col_width = 38
            col_gap = 20
            total_cols_width = (3 * col_width) + (2 * col_gap) # 114 + 40 = 154
            left_margin = (width - total_cols_width) // 2 # 21px

            font_col_title = load_font(18)
            font_col_val = load_font(22)

            bar_top_y = 65
            bar_height = 80

            for i, (c_label, val, is_t, unit) in enumerate(columns_data):
                col_x = left_margin + i * (col_width + col_gap)

                # 1. Render Top Column Title (CPU, MEM, TMP)
                title_w = draw.textlength(c_label, font=font_col_title)
                draw.text((col_x + (col_width - title_w) / 2, 42), c_label, fill=(220, 220, 220), font=font_col_title)

                # 2. Render Vertical Track (background)
                draw.rectangle([col_x, bar_top_y, col_x + col_width, bar_top_y + bar_height], fill=(40, 40, 40))

                # 3. Render Filled Vertical Bar (bottom-up) with interpolated solid color
                if val is not None:
                    if is_t:
                        # Temperature scale: 20°C (0% height) to 100°C (100% height)
                        pct_clamped = min(100.0, max(0.0, ((float(val) - 20.0) / (100.0 - 20.0)) * 100.0))
                    else:
                        # Standard usage % (0% to 100%)
                        pct_clamped = min(100.0, max(0.0, float(val)))

                    fill_h = int((pct_clamped / 100.0) * bar_height)
                    if fill_h > 0:
                        bar_color = get_scale_color(pct_clamped)
                        fill_top_y = bar_top_y + bar_height - fill_h
                        draw.rectangle([col_x, fill_top_y, col_x + col_width, bar_top_y + bar_height], fill=bar_color)

                # 4. Render Bottom Column Value (clean numbers only, e.g. "35", "62", "42")
                val_str = f"{int(round(val))}" if val is not None else "--"
                val_w = draw.textlength(val_str, font=font_col_val)
                draw.text((col_x + (col_width - val_w) / 2, bar_top_y + bar_height + 6), val_str, fill=(255, 255, 255), font=font_col_val)

        # 5. Render Status / Value Text (at the bottom)
        if cpu_pct is not None or mem_pct is not None or temp_val is not None:
            status_text = ""
        elif not reachable:
            status_text = "OFFLINE"
        elif text_override:
            status_text = text_override
        elif is_on:
            if device_type == "light" and brightness is not None:
                status_text = f"ON - {brightness}%"
            else:
                status_text = "ON"
        else:
            status_text = "OFF"

        font_status = load_font(font_size_status)
        status_w = draw.textlength(status_text, font=font_status)
        # Calculate vertically centered bottom offset relative to text height to prevent cutoff
        draw.text(((width - status_w) // 2, height - margin_status), status_text, fill=fg_color, font=font_status, stroke_width=stroke_w, stroke_fill=stroke_f)

        # 6. Save or push the rendering
        if self.simulator_mode:
            # Save as local PNG
            out_path = os.path.join(self.output_sim_dir, f"button_{index}.png")
            try:
                img.save(out_path)
                # We do not flood logs for the clock updates to keep terminal readable
                if device_type != "widget":
                    logging.info(f"DeckManager (SIM): Saved button {index} screen to -> {out_path}")
            except Exception as e:
                logging.error(f"DeckManager (SIM): Failed to save button {index} image: {e}")
        else:
            # Physical deck communication
            self._store_hw_image(index, img)

    def _store_hw_image(self, index: int, img):
        """
        Saves a rendered image for a grid cell into the icon cache and schedules the page upload.
        """
        try:
            pixels = img.tobytes()
            if self._last_pixels.get(index) == pixels:
                return

            # Clean up stale cached images for this button index to prevent disk accumulation.
            # Recent files are kept: a queued USB upload may still reference an older snapshot of this button.
            now_ms = int(time.time() * 1000)
            for filename in os.listdir(self.cache_dir):
                if filename.startswith(f"button_{index}_") and filename.endswith(".png"):
                    try:
                        file_ms = int(filename[len(f"button_{index}_"):-len(".png")])
                    except ValueError:
                        continue
                    if now_ms - file_ms < self.CACHE_GRACE_MS:
                        continue
                    try:
                        os.remove(os.path.join(self.cache_dir, filename))
                    except Exception as e:
                        logging.warning(f"DeckManager: Failed to delete old cached file {filename}: {e}")

            # Save the rendered Pillow image with a unique timestamp to bypass firmware caches
            timestamp = int(time.time() * 1000)
            icon_name = f"button_{index}_{timestamp}.png"
            img_path = os.path.join(self.cache_dir, icon_name)
            img.save(img_path)
            
            # Update our active buttons map
            self.active_buttons[index] = {
                'name': '',
                'icon': icon_name
            }
            self._last_pixels[index] = pixels
            
            # Trigger the hardware update
            self._hw_update_buttons()
        except Exception as e:
            logging.error(f"DeckManager (HW): Failed to update button {index} display: {e}")

    def close(self):
        """
        Safely disconnect from the physical deck.
        """
        if self.deck and self.has_hardware:
            try:
                self.deck.close()
                logging.info("DeckManager: Disconnected from Ulanzi D200.")
            except Exception as e:
                logging.error(f"DeckManager: Error during close: {e}")
