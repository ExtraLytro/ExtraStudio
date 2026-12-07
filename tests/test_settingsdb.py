"""Settings browser tests (no hardware; the dump format is from a real F01).

    .venv/Scripts/python tests/test_settingsdb.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from extralytro import settingsdb as D  # noqa: E402


def _dump(pairs):
    """Format like the camera: blue ANSI, blank lines, the prompt at the end."""
    body = "".join(f"\x1b[34m{k}: \x1b[m\x1b[34m{v}\n\n\x1b[m" for k, v in pairs)
    return "\n\n" + body + "\\DCIM> "


PAIRS = [("Version", "1000075"), ("ExposureCompensation", "0.0"),
         ("ManualESSID", '"lytro"'), ("ManualAuthToken", '""'),
         ("EnableManualControls", "0"),                       # the stray int duplicate
         ("HotPixelCalDone", "true"), ("CaptureCount", "122"),
         ("LastBatteryLevel", "0.91608488559722900390625"),
         ("EnableManualControls", "false"), ("ShareModePassphrase", '"12345678"'),
         ("NewRamOnly", "5")]
FILES = {
    "SETTINGS": {"Version": 1000075, "ExposureCompensation": 0.0, "ManualESSID": "lytro",
                 "ManualAuthToken": "", "OnlyInFile": True},
    "USER": {"CaptureCount": 121, "LastBatteryLevel": 0.91608488559722900390625,
             "EnableManualControls": False, "ShareModePassphrase": "12345678"},
    "STATE": {"HotPixelCalDone": True},
}


def test_parse_dump():
    got = D.parse_dump(_dump(PAIRS))
    assert [k for k, _, _ in got] == [k for k, _ in PAIRS]
    assert got[0] == ("Version", "1000075", "int")
    assert got[2] == ("ManualESSID", "lytro", "string")
    assert got[3] == ("ManualAuthToken", "", "string")
    assert got[5] == ("HotPixelCalDone", "true", "bool")
    assert got[7][2] == "float"


def test_combine_files_and_flags():
    by = {}
    ss = D.combine(_dump(PAIRS), FILES)
    for s in ss:
        by.setdefault(s.key, []).append(s)
    assert by["Version"][0].file == "SETTINGS" and not by["Version"][0].notes
    assert by["HotPixelCalDone"][0].file == "STATE"
    cc = by["CaptureCount"][0]                       # 122 in RAM, 121 saved
    assert cc.unsaved and any("not saved yet" in n for n in cc.notes)
    lb = by["LastBatteryLevel"][0]
    assert lb.file == "USER" and not lb.unsaved      # float formatting agrees
    stray, real = by["EnableManualControls"]
    assert stray.kind == "int" and stray.file == "" and any("RAM only" in n for n in stray.notes)
    assert any("duplicate" in n for n in stray.notes) and any("duplicate" in n for n in real.notes)
    assert real.file == "USER" and not real.unsaved
    assert by["NewRamOnly"][0].file == "" and any("RAM only" in n for n in by["NewRamOnly"][0].notes)
    assert any("not in RAM" in n for n in by["OnlyInFile"][0].notes)
    assert by["ShareModePassphrase"][0].secret and by["ManualAuthToken"][0].secret
    assert "ISO = 50" in by["Version"][0].meaning or by["Version"][0].meaning


def test_export_masks_secrets():
    ss = D.combine(_dump(PAIRS), FILES)
    j = D.to_json(ss)
    pw = [e for e in j["settings"] if e["key"] == "ShareModePassphrase"][0]
    assert pw["value"] == "••••" and pw["saved"] == "••••"
    assert "12345678" not in json.dumps(j)
    j2 = D.to_json(ss, show_secrets=True)
    assert "12345678" in json.dumps(j2)


class FakeCam:
    transport = "usb"

    def __init__(self):
        self.cmds, self.files = [], []

    def shell(self, cmd, timeout=None, **_):
        self.cmds.append(cmd)
        return _dump(PAIRS)

    def download_file(self, path):
        self.files.append(path)
        name = path.split("\\")[-1][:-4]
        if name == "STATE":
            raise IOError("gone")
        return json.dumps(FILES[name], indent=4).encode() + b"\x00"


def test_read_only_reads():
    cam = FakeCam()
    ss, dump, raw = D.read(cam)
    assert cam.cmds == ["rfisettings"]               # nothing else is sent
    assert cam.files == ["B:\\SETTINGS.TXT", "B:\\USER.TXT", "B:\\STATE.TXT"]
    assert raw["STATE"] is None
    hp = [s for s in ss if s.key == "HotPixelCalDone"][0]
    assert hp.file == "" and any("RAM only" in n for n in hp.notes)   # file unreadable
    assert [s for s in ss if s.key == "Version"][0].file == "SETTINGS"


def test_dialog_shows_and_masks():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from studio.settings_dialog import SettingsDialog, MASK
    dlg = SettingsDialog()
    dlg.show_settings(D.combine(_dump(PAIRS), FILES))
    t = dlg.table
    rows = {t.item(r, 0).text(): t.item(r, 1).text() for r in range(t.rowCount())}
    assert rows["ShareModePassphrase"] == MASK and rows["ManualESSID"] == "lytro"
    assert rows["ManualAuthToken"] == ""            # empty secrets aren't masked
    dlg.chk_secrets.setChecked(True)
    rows = {t.item(r, 0).text(): t.item(r, 1).text() for r in range(t.rowCount())}
    assert rows["ShareModePassphrase"] == "12345678"
    dlg.chk_notes.setChecked(True)
    keys = {t.item(r, 0).text() for r in range(t.rowCount())}
    assert "Version" not in keys and "EnableManualControls" in keys and "CaptureCount" in keys
    dlg.filter.setText("hot-pixel")
    assert t.rowCount() == 0                         # HotPixelCalDone has no notes
    dlg.chk_notes.setChecked(False)
    assert t.rowCount() == 1
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "s.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(D.to_json(dlg.settings), f)
        assert "12345678" not in open(p, encoding="utf-8").read()
    app.processEvents()


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok", fn.__name__)
    print(f"all {len(fns)} settingsdb tests passed")
