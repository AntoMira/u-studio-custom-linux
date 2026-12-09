import logging
import json
import os
import threading
import time
from typing import Dict, Any, Optional, Callable

try:
    import paho.mqtt.client as mqtt
    PAHO_AVAILABLE = True
except ImportError:
    PAHO_AVAILABLE = False
    mqtt = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def parse_tasmota_payload(payload_str: str) -> Dict[str, Any]:
    """
    Parses Tasmota MQTT telemetry JSON string and extracts temperature, humidity, power, and current.
    Supports common Tasmota sensor sub-keys (e.g. AM2301, DHT11, ENERGY, etc.)
    or flat JSON structures.
    """
    result = {
        "temperature": None,
        "humidity": None,
        "power": None,
        "current": None,
        "raw": None
    }
    
    if not payload_str:
        return result

    try:
        data = json.loads(payload_str)
        result["raw"] = data
        if isinstance(data, (int, float)):
            result["temperature"] = float(data)
            return result
        if not isinstance(data, dict):
            return result
    except (json.JSONDecodeError, TypeError):
        # Fallback if payload is a raw numeric string
        try:
            val = float(payload_str)
            result["temperature"] = val
            return result
        except ValueError:
            return result

    temp_keys = {"temperature", "temp", "temp_c", "temp_celsius"}
    hum_keys = {"humidity", "hum", "humidity_pct"}
    power_keys = {"power", "activepower", "active_power", "watts", "watt"}
    current_keys = {"current", "amperes", "ampere", "amps", "amp"}

    def extract_from_dict(d: dict):
        temp_val = None
        hum_val = None
        power_val = None
        current_val = None

        for k, v in d.items():
            k_lower = str(k).lower()
            if k_lower in temp_keys and isinstance(v, (int, float)):
                temp_val = float(v)
            elif k_lower in hum_keys and isinstance(v, (int, float)):
                hum_val = float(v)
            elif k_lower in power_keys and isinstance(v, (int, float)):
                power_val = float(v)
            elif k_lower in current_keys and isinstance(v, (int, float)):
                current_val = float(v)
            elif isinstance(v, dict):
                # Search sub-dictionaries (e.g., d["AM2301"] or d["ENERGY"])
                sub_t, sub_h, sub_p, sub_c = extract_from_dict(v)
                if sub_t is not None and temp_val is None:
                    temp_val = sub_t
                if sub_h is not None and hum_val is None:
                    hum_val = sub_h
                if sub_p is not None and power_val is None:
                    power_val = sub_p
                if sub_c is not None and current_val is None:
                    current_val = sub_c

        return temp_val, hum_val, power_val, current_val

    t, h, p, c = extract_from_dict(data)
    result["temperature"] = t
    result["humidity"] = h
    result["power"] = p
    result["current"] = c

    return result


class MqttService:
    """
    MQTT Service for subscribing to Tasmota and generic MQTT sensor topics with authentication.
    Handles background connection, reconnection, and thread-safe topic payload parsing.
    """
    def __init__(self, broker: str = "", port: int = 1883, username: str = "", password: str = "", enabled: bool = True, state_file: str = ""):
        self.broker = broker.strip() if broker else ""
        self.port = int(port) if port else 1883
        self.username = username.strip() if username else ""
        self.password = password if password else ""
        self.enabled = enabled and bool(self.broker)
        
        self.client = None
        self.subscribed_topics: Dict[str, list] = {}
        self.latest_data: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self.connected = False
        # Persistence: sensors that report only hourly must survive a service restart.
        self.state_file = state_file
        self.history: Dict[str, list] = {}   # topic -> [[ts, temperature], ...] (last HISTORY_SECONDS)
        self._last_save = 0.0
        self._load_state()

    HISTORY_SECONDS = 6 * 3600

    def _load_state(self):
        if not self.state_file or not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file, "r") as f:
                saved = json.load(f)
            self.latest_data = saved.get("latest", {})
            self.history = saved.get("history", {})
            logging.info(f"MqttService: Restored {len(self.latest_data)} stored topic reading(s).")
        except Exception as e:
            logging.warning(f"MqttService: Could not load stored state: {e}")

    def _save_state(self, force: bool = False):
        if not self.state_file:
            return
        now = time.time()
        if not force and now - self._last_save < 30:
            return
        self._last_save = now
        try:
            with self._lock:
                latest = {t: {k: v for k, v in d.items() if k != "raw"} for t, d in self.latest_data.items()}
                snapshot = {"latest": latest, "history": self.history}
                payload = json.dumps(snapshot)
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            tmp = self.state_file + ".tmp"
            with open(tmp, "w") as f:
                f.write(payload)
            os.replace(tmp, self.state_file)
        except Exception as e:
            logging.warning(f"MqttService: Could not save state: {e}")

    def get_trend(self, topic: str, min_age: float = 2700, threshold: float = 0.3) -> Optional[int]:
        """
        +1 warming, -1 cooling, 0 steady, None if there is not enough history.
        Compares the latest temperature with the newest stored reading at least `min_age` seconds older
        (hourly sensors -> previous report), falling back to the oldest one if it is >= 20 min old.
        """
        with self._lock:
            hist = list(self.history.get(topic, []))
        if len(hist) < 2:
            return None
        cur_ts, cur_t = hist[-1]
        older = [h for h in hist[:-1] if cur_ts - h[0] >= min_age]
        ref = older[-1] if older else (hist[0] if cur_ts - hist[0][0] >= 1200 else None)
        if ref is None:
            return None
        delta = cur_t - ref[1]
        return 1 if delta >= threshold else (-1 if delta <= -threshold else 0)

    def start(self):
        """
        Starts the MQTT background client loop if enabled and paho-mqtt is installed.
        """
        if not self.enabled:
            logging.info("MqttService: MQTT service is disabled or no broker configured.")
            return

        if not PAHO_AVAILABLE:
            logging.warning("MqttService: paho-mqtt library is not installed. MQTT service operating in offline mode.")
            return

        try:
            # Handle paho-mqtt 2.x and 1.x compatibility
            try:
                self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
            except AttributeError:
                self.client = mqtt.Client()

            if self.username:
                self.client.username_pw_set(self.username, self.password)

            self.client.on_connect = self._on_connect
            self.client.on_disconnect = self._on_disconnect
            self.client.on_message = self._on_message

            logging.info(f"MqttService: Connecting to MQTT broker {self.broker}:{self.port}...")
            self.client.connect_async(self.broker, self.port, keepalive=60)
            self.client.loop_start()
        except Exception as e:
            logging.error(f"MqttService: Failed to initialize MQTT client: {e}")

    def stop(self):
        """
        Stops the MQTT client loop and disconnects.
        """
        if self.client:
            try:
                self.client.loop_stop()
                self.client.disconnect()
            except Exception as e:
                logging.error(f"MqttService: Error stopping client: {e}")

    def register_topic(self, topic: str, callback: Optional[Callable[[str, Dict[str, Any]], None]] = None):
        """
        Registers a topic to subscribe to and optional callback when data updates.
        """
        if not topic:
            return

        topic = topic.strip()
        with self._lock:
            if topic not in self.subscribed_topics:
                self.subscribed_topics[topic] = []
            if callback and callback not in self.subscribed_topics[topic]:
                self.subscribed_topics[topic].append(callback)

        # If already connected, subscribe immediately
        if self.client and self.connected:
            try:
                self.client.subscribe(topic)
                logging.info(f"MqttService: Subscribed to topic: {topic}")
            except Exception as e:
                logging.error(f"MqttService: Failed to subscribe to {topic}: {e}")

    def get_latest_data(self, topic: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves the latest parsed sensor data for a topic.
        """
        with self._lock:
            return self.latest_data.get(topic)

    def _on_connect(self, client, userdata, flags, rc):
        if rc == 0:
            logging.info("MqttService: Connected to MQTT broker successfully.")
            self.connected = True
            with self._lock:
                topics_to_sub = list(self.subscribed_topics.keys())
            for topic in topics_to_sub:
                try:
                    client.subscribe(topic)
                    logging.info(f"MqttService: Subscribed to topic: {topic}")
                except Exception as e:
                    logging.error(f"MqttService: Failed to subscribe to {topic}: {e}")
        else:
            logging.error(f"MqttService: Failed to connect to MQTT broker, return code: {rc}")
            self.connected = False

    def _on_disconnect(self, client, userdata, rc):
        logging.warning(f"MqttService: Disconnected from MQTT broker (rc: {rc}). Reconnecting automatically...")
        self.connected = False

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        try:
            payload_str = msg.payload.decode("utf-8", errors="ignore").strip()
            parsed = parse_tasmota_payload(payload_str)
            parsed["updated_at"] = time.time()

            callbacks = []
            with self._lock:
                self.latest_data[topic] = parsed
                temp = parsed.get("temperature")
                if temp is not None:
                    hist = self.history.setdefault(topic, [])
                    if not hist or parsed["updated_at"] - hist[-1][0] >= 300:
                        hist.append([parsed["updated_at"], temp])
                    cutoff = parsed["updated_at"] - self.HISTORY_SECONDS
                    self.history[topic] = [h for h in hist if h[0] >= cutoff]
                if topic in self.subscribed_topics:
                    callbacks = list(self.subscribed_topics[topic])

            self._save_state()
            for cb in callbacks:
                try:
                    cb(topic, parsed)
                except Exception as e:
                    logging.error(f"MqttService: Exception in topic callback for {topic}: {e}")
        except Exception as e:
            logging.error(f"MqttService: Error processing MQTT message on {topic}: {e}")
