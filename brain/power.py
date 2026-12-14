"""AC/battery detection via /sys/class/power_supply."""

from pathlib import Path

_PS = Path("/sys/class/power_supply")


def on_ac_power() -> bool:
    """True if any mains adapter reports online (or no battery exists)."""
    if not _PS.exists():
        return True
    has_battery = False
    for dev in _PS.iterdir():
        kind = (dev / "type").read_text().strip() if (dev / "type").exists() else ""
        if kind == "Mains" and (dev / "online").read_text().strip() == "1":
            return True
        has_battery |= kind == "Battery"
    return not has_battery
