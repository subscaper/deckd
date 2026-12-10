"""CPU load key: colour shifts green -> amber -> red and pulses when busy."""
import json
import time


def sample():
    with open("/proc/stat") as f:
        vals = list(map(int, f.readline().split()[1:]))
    idle = vals[3] + vals[4]
    return idle, sum(vals)


i1, t1 = sample()
time.sleep(0.4)
i2, t2 = sample()
load = 100 * (1 - (i2 - i1) / max(1, t2 - t1))

bg = "#15803d" if load < 40 else "#b45309" if load < 80 else "#b91c1c"
print(json.dumps({"glyph": f"{load:.0f}%", "label": "CPU", "bg": bg,
                  "effect": "pulse" if load >= 80 else "none"}))
