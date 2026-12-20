"""Read the selected physical speaker only. No transport or microphone commands."""
from dataclasses import dataclass
from queue import SimpleQueue, Empty
from threading import Thread
import time


@dataclass(frozen=True)
class SpeakerStatus:
    model: str = "Sonos"
    level: int | None = None
    power: str = ""
    trueplay: bool | None = None
    error: str = ""


def as_flag(value):
    s = str(value).strip().lower()
    if s in ("true", "1", "yes", "charging"):
        return True
    if s in ("false", "0", "no", "discharging", "not_charging"):
        return False
    return None


def calibration_label(info):
    """Never infer automatic tuning from the legacy calibration flags."""
    if info is None:
        return "Trueplay  --"
    if info.model.strip().casefold() == "sonos move 2":
        return "Auto Trueplay  ·  Check Sonos app"
    state = {None: "status unknown", True: "on", False: "off"}[info.trueplay]
    return "Trueplay  ·  " + state


def battery(data):
    raw = data.get("Level")
    text = str(raw).strip().rstrip("%")
    level = int(text) if text.isdecimal() and len(text) <= 3 and int(text) <= 100 else None
    source = str(data.get("PowerSource", "")).upper()
    power = {"SONOS_CHARGING_RING": "Dock", "SONOS_CHARGING_BASE": "Dock",
             "BATTERY": "Battery", "BATTERY_POWER": "Battery",
             "USB_POWER": "USB", "USB_C": "USB-C", "USB": "USB"}.get(source, "")
    charging = as_flag(data.get("Charging", data.get("ChargingState", data.get("IsCharging"))))
    if level == 100:
        return level, "Full" + (" / " + power if power and power != "Battery" else "")
    if charging is True:
        return level, "Charging" + (" / " + power if power and power != "Battery" else "")
    if charging is False and power not in ("", "Battery"):
        return level, power + " / idle"
    return level, power


def read_status(ip, uid, factory=None):
    if factory is None:
        from soco import SoCo
        factory = SoCo
    try:
        device = factory(ip)
        if not uid or device.uid != uid:
            return SpeakerStatus(error="Room changed. Refresh speakers.")
    except Exception:
        return SpeakerStatus(error="Speaker unreachable")
    try:
        info = device.get_speaker_info(timeout=2) or {}
        model = info.get("model_name") or "Sonos"
    except Exception:
        model = "Sonos"
    try:
        level, power = battery(device.get_battery_info(timeout=2))
    except Exception:
        level, power = None, ""
    # General RoomCalibration status is NOT confirmation that Auto Trueplay
    # is actively tuning, or that a physical microphone switch is enabled.
    try:
        status = device.renderingControl.GetRoomCalibrationStatus([("InstanceID", 0)], timeout=2)
        tp = (as_flag(status.get("RoomCalibrationEnabled"))
              if as_flag(status.get("RoomCalibrationAvailable")) else None)
    except Exception:
        tp = None
    return SpeakerStatus(model, level, power, tp)


class StatusPoller:
    """One bounded worker. Ignore stale results, even on A -> B -> A changes."""
    def __init__(self, read=read_status):
        self.read = read
        self.responses = SimpleQueue()
        self.pending = False
        self.ticket = 0
        self.selected = None
        self.due = 0
        self.last = None
        self.expires = 0

    def select(self, ip, uid):
        self.ticket += 1
        self.selected = (ip, uid) if ip and uid else None
        self.last = None
        self.due = 0

    def poll(self):
        now = time.monotonic()
        try:
            ticket, result, when = self.responses.get_nowait()
        except Empty:
            pass
        else:
            self.pending = False
            if ticket == self.ticket:
                self.last = result
                self.due = when + 30
                self.expires = when + 45
        if self.last and now > self.expires:
            self.last = SpeakerStatus(error="Status expired")
        if self.selected and not self.pending and now >= self.due:
            self.pending = True
            Thread(target=self._worker, args=(self.ticket, self.selected), daemon=True).start()
        return self.last

    def _worker(self, ticket, selected):
        try:
            result = self.read(*selected)
        except Exception:
            result = SpeakerStatus(error="Status unavailable")
        self.responses.put((ticket, result, time.monotonic()))
