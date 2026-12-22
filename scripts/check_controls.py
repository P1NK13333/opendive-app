"""Open a real app and check that its windows and buttons are found. Run by the Mac and Windows builds.

    python scripts/check_controls.py
"""
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from opendive import elements  # noqa: E402
from opendive.screen import ScreenCapturer  # noqa: E402
from opendive.windows import CannotTell, open_apps, privacy, visible_windows  # noqa: E402

MAC = sys.platform == "darwin"
if MAC:
    app, menu = "TextEdit", "File"
    subprocess.run(["open", "-a", "TextEdit", __file__], check=True)
else:
    app, menu = "notepad", "File"
    subprocess.Popen(["notepad.exe", __file__])

for _ in range(30):
    time.sleep(1)
    windows = visible_windows()
    if any(n.lower() == app.lower() for n in open_apps(windows)):
        break
else:
    sys.exit(f"{app} not found among {[w.names for w in windows]}")
time.sleep(2)
windows = visible_windows()
print("windows, front to back:", [(w.names, w.box, w.solid) for w in windows][:12])

# its window must be dark in what the model gets
target = next(w for w in windows if any(n.lower() == app.lower() for n in w.names) and w.box[3] - w.box[1] > 80)
privacy.configure(True, [app])
frame = ScreenCapturer(1280).capture()
privacy.configure(True, [])
middle = (target.box[0] + target.box[2]) // 2, (target.box[1] + target.box[3]) // 2
front = next(w for w in windows if w.solid and w.box[0] <= middle[0] < w.box[2] and w.box[1] <= middle[1] < w.box[3])
print("hidden in the middle of", app, ":", frame.is_hidden(*middle), "| in front there:", front.names)
if front is target and not frame.is_hidden(*middle):
    sys.exit("the app's window was not hidden")

try:
    start = time.monotonic()
    found = elements.controls()
except CannotTell as e:
    if "allowed" in str(e):
        print("skipped: this machine doesn't grant Accessibility")
        sys.exit(0)
    sys.exit(f"no controls: {e}")
print(f"{len(found)} controls in {time.monotonic() - start:.2f} s:", [c.name for c in found if c.name][:40])
if elements.find(menu, found) is None:
    sys.exit(f"no single control called {menu!r}")
print(len(elements.numbered(found)), "would get a number")
