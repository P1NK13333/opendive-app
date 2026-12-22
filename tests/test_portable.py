"""The portable Windows version keeps its files in its own folder and leaves the PC alone."""
import sys
from pathlib import Path

import pytest

from opendive import autostart, config
from opendive.config import Settings


@pytest.fixture
def app_folder(tmp_path, monkeypatch):
    """A Windows app folder on a stick, on a PC whose own OpenDive folder is elsewhere."""
    folder = tmp_path / "stick" / "OpenDive"
    folder.mkdir(parents=True)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(folder / "OpenDive.exe"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "pc"))
    return folder


def test_portable_app_keeps_settings_in_its_own_folder(app_folder, tmp_path):
    (app_folder / "portable.txt").write_text("")
    Settings(anthropic_api_key="x").save()
    assert (app_folder / "Data" / "settings.json").exists()
    assert not (tmp_path / "pc").exists()
    assert Settings.load().anthropic_api_key == "x"


def test_installed_app_keeps_settings_in_the_user_folder(app_folder, tmp_path):
    Settings().save()
    assert (tmp_path / "pc" / "OpenDive" / "settings.json").exists()
    assert not (app_folder / "Data").exists()


def test_running_from_source_is_never_portable(app_folder, monkeypatch):
    (app_folder / "portable.txt").write_text("")
    monkeypatch.setattr(sys, "frozen", False)
    assert not config.is_portable()


def test_portable_app_says_so_when_its_folder_is_read_only(app_folder):
    (app_folder / "portable.txt").write_text("")
    (app_folder / "Data").write_text("in the way")      # like a stick that can't be written to
    assert str(app_folder) in config.portable_problem()


def test_no_problem_when_the_folder_is_writable(app_folder):
    (app_folder / "portable.txt").write_text("")
    assert config.portable_problem() == ""
    assert list((app_folder / "Data").iterdir()) == []


def test_installed_app_has_no_portable_problem(app_folder, tmp_path):
    assert config.portable_problem() == ""


@pytest.mark.parametrize("portable", [True, False])
def test_portable_app_leaves_start_at_login_alone(portable, tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from PySide6.QtWidgets import QApplication
    from opendive.ui import SettingsDialog, WelcomeDialog
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Settings, "path", classmethod(lambda cls: tmp_path / "settings.json"))
    monkeypatch.setattr(config, "is_portable", lambda: portable)
    changed = []
    monkeypatch.setattr(autostart, "is_enabled", lambda: False)
    monkeypatch.setattr(autostart, "set_enabled", changed.append)
    welcome = WelcomeDialog(Settings(), "x")
    assert welcome.login.isHidden() is portable
    welcome.apply()
    settings = SettingsDialog(Settings())
    assert settings.login.isHidden() is portable
    settings.login.setChecked(True)
    settings.apply()
    assert changed == ([] if portable else [True, True])
    del app


def test_zip_holds_the_app_and_the_marker_but_no_personal_data(tmp_path):
    import subprocess
    import zipfile
    built = tmp_path / "OpenDive"
    (built / "_internal").mkdir(parents=True)
    (built / "OpenDive.exe").write_bytes(b"exe")
    (built / "_internal" / "a.dll").write_bytes(b"dll")
    (built / "Data").mkdir()                             # left behind by someone trying the build
    (built / "Data" / "settings.json").write_text("key")
    script = Path(__file__).parent.parent / "packaging" / "windows" / "make_portable.py"
    out = tmp_path / "portable.zip"
    subprocess.run([sys.executable, str(script), str(built), str(out)], check=True)
    with zipfile.ZipFile(out) as z:
        assert sorted(z.namelist()) == ["OpenDive/OpenDive.exe", "OpenDive/_internal/a.dll", "OpenDive/portable.txt"]
        assert z.read("OpenDive/OpenDive.exe") == b"exe"
    assert not (built / "portable.txt").exists()         # the installer is made from this folder
