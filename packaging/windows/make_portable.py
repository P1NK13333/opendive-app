"""Make the portable Windows zip from the built app folder, without changing that folder.

    python packaging/windows/make_portable.py dist/OpenDive dist/OpenDive-0.2.0-Windows-Portable.zip
"""
import sys
import zipfile
from pathlib import Path

MARKER = """This file makes OpenDive portable: settings, what it learned and logs are kept in the
Data folder next to OpenDive.exe. Keep this file in place.

Your Claude key is stored in Data as plain text. Anyone who gets this folder can use it.
"""


def main(app: Path, out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in sorted(app.rglob("*")):
            rel = f.relative_to(app)
            if f.is_file() and rel.parts[0] != "Data":
                z.write(f, Path("OpenDive") / rel)
        z.writestr("OpenDive/portable.txt", MARKER.replace("\n", "\r\n"))
    print(f"{out} ({out.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
