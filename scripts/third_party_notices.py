"""Write THIRD_PARTY_NOTICES.txt with the license of every bundled package (run before building)."""
import importlib.metadata as md
from pathlib import Path

lines = ["OpenDive includes the following open-source software.", "",
         "PySide6 / Qt are used under the GNU LGPL v3. The Qt libraries are shipped as separate shared",
         "libraries and can be replaced. Source: https://code.qt.io and https://download.qt.io", ""]
for dist in sorted(md.distributions(), key=lambda d: (d.metadata["Name"] or "").lower()):
    name = dist.metadata["Name"]
    if not name or name.lower() in ("pip", "setuptools", "wheel", "pyinstaller", "pyinstaller-hooks-contrib"):
        continue
    lic = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
    if not lic or len(lic) > 80:
        cls = [c.split("::")[-1].strip() for c in dist.metadata.get_all("Classifier") or [] if c.startswith("License")]
        lic = ", ".join(cls) or (lic[:80] + "..." if lic else "see package")
    home = dist.metadata.get("Home-page") or ""
    lines.append(f"{name} {dist.version} - {lic} {home}".rstrip())
Path(__file__).resolve().parent.parent.joinpath("THIRD_PARTY_NOTICES.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
print("wrote THIRD_PARTY_NOTICES.txt")
