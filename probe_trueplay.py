"""Read-only probe for initial DeviceProperties and RenderingControl events."""
import json
from pathlib import Path
import argparse
import soco
from soco import events

def main():
    report = {}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ip", help="IPv4 address of the speaker to inspect")
    device = soco.SoCo(parser.parse_args().ip)
    for name in ("deviceProperties", "renderingControl"):
        sub = None
        try:
            sub = getattr(device, name).subscribe(requested_timeout=30, auto_renew=False)
            event = sub.events.get(timeout=8)
            values = {}
            for k, v in event.variables.items():
                if any(w in k.lower() for w in ("calib", "mic", "trueplay")):
                    values[k] = v
            report[name] = values
        except Exception as exc:
            report[name] = {"error": type(exc).__name__}
        finally:
            if sub is not None:
                sub.unsubscribe()
    events.event_listener.stop()
    Path(__file__).with_suffix(".json").write_text(json.dumps(report, indent=2), encoding="utf-8")

if __name__ == "__main__":
    main()
