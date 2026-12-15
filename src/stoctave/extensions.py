"""Optional data-only search extensions. No imports or requests at startup."""
import json
from pathlib import Path
from sqlite3 import Error as DatabaseError
import re
from urllib.parse import urlencode, urlsplit

KEY = "search_extensions_v1"
LIMIT = 32


def validate(data):
    if not isinstance(data, dict) or set(data) != {"api", "id", "name", "revision", "kind", "endpoint", "parameter"}:
        raise ValueError("Choose a Stoctave search extension.")
    if type(data["api"]) is not int or data["api"] != 1 or data["kind"] not in ("metadata", "lyrics"):
        raise ValueError("This extension requires an unsupported API or capability.")
    if type(data["revision"]) is not int or not 1 <= data["revision"] <= 999999:
        raise ValueError("Invalid extension revision.")
    for key, rule in (("id", r"[a-z][a-z0-9.-]{1,63}"), ("name", r"[\w .-]{1,48}"),
                      ("parameter", r"[a-zA-Z][a-zA-Z0-9_-]{0,31}"),
                      ("endpoint", r"https://[a-z0-9.-]{3,180}/[a-zA-Z0-9_./-]{0,160}")):
        if not isinstance(data[key], str) or not re.fullmatch(rule, data[key]) or not data[key].strip():
            raise ValueError("Invalid extension field — " + key)
    host = urlsplit(data["endpoint"]).hostname
    if not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,63}", host) or host.endswith(".local"):
        raise ValueError("Enter a public HTTPS search endpoint.")
    return data


def read_extension(path):
    with Path(path).open("rb") as source:
        content = source.read(4097)
    if len(content) > 4096:
        raise ValueError("Extension manifests are limited to 4 KiB.")
    try:
        return validate(json.loads(content))
    except RecursionError:
        raise ValueError("Invalid extension manifest.") from None


def installed(db):
    try:
        rows = db.setting(KEY, [])
    except (ValueError, RecursionError):
        return {}
    entries = {}
    if isinstance(rows, list):
        for row in rows[:LIMIT]:
            try:
                spec = validate(row["manifest"])
                entries[spec["id"]] = (spec, row.get("enabled") is True)
            except (KeyError, ValueError, TypeError):
                continue
    return entries


def change(db, spec, action):
    entries = installed(db)
    key = validate(spec)["id"]
    previous = entries.get(key)
    if action == "install":
        if previous and spec["revision"] <= previous[0]["revision"]:
            raise ValueError("Select a newer revision for this extension.")
        if not previous and len(entries) >= LIMIT:
            raise ValueError("Remove an extension before adding another.")
        entries[key] = (spec, False)
    elif not previous or previous[0] != spec:
        raise ValueError("The installed extension changed. Reopen the manager.")
    elif action == "remove":
        del entries[key]
    elif action in ("enable", "disable"):
        entries[key] = (spec, action == "enable")
    else:
        raise ValueError("Unknown action.")
    db.configure(KEY, [{"manifest": row, "enabled": enabled} for row, enabled in entries.values()])


def search(host, spec, track):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox
    from .connectivity import open_link, require_network
    try:
        require_network()
    except ValueError as exc:
        host.notify(str(exc))
        return
    if installed(host.db).get(spec["id"]) != (spec, True):
        return
    terms = " ".join(part[:150] for part in (track.artist, track.title) if part)
    prompt = QMessageBox(host)
    prompt.setTextFormat(Qt.TextFormat.PlainText)
    prompt.setWindowTitle(host.text("Online lookup"))
    prompt.setText(host.text("Open this search in your browser?") + "\n" + spec["endpoint"] + "\n" + terms)
    prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    prompt.setDefaultButton(QMessageBox.StandardButton.No)
    answer = prompt.exec()
    prompt.deleteLater()
    if answer == QMessageBox.StandardButton.Yes:
        open_link(host, spec["endpoint"] + "?" + urlencode({spec["parameter"]: terms}))


def manage(host):
    from PySide6.QtWidgets import QDialog, QFileDialog, QListWidget, QMessageBox
    from .ui import ActionGrid, button, label, stack
    t = host.text
    dialog = QDialog(host)
    dialog.setWindowTitle(t("Manage extensions"))
    layout = stack(dialog, margins=16, spacing=10)
    info = label(t("Search extensions can open a browser with the artist and title after confirmation. "
                   "They cannot read files, passwords or audio."), "muted")
    info.setWordWrap(True)
    layout.addWidget(info)
    listing = QListWidget()
    layout.addWidget(listing)
    entries = []

    def refresh():
        listing.clear()
        entries[:] = installed(host.db).values()
        for row, enabled in entries:
            status = t("Enabled" if enabled else "Disabled")
            listing.addItem(f"{row['name']} · {row['kind']} · v{row['revision']} · {status}\n{row['endpoint']}")
        listing.setCurrentRow(0)

    def run(action):
        try:
            if action == "install":
                path, _ = QFileDialog.getOpenFileName(dialog, t("Install or update…"), "", "JSON (*.json)")
                if not path:
                    return
                spec = read_extension(path)
            else:
                if listing.currentRow() < 0:
                    return
                spec, enabled = entries[listing.currentRow()]
                if action == "toggle":
                    action = "disable" if enabled else "enable"
            title = t({"install": "Install or update…", "enable": "Enable", "disable": "Disable", "remove": "Remove"}[action])
            detail = f"{spec['name']} · {spec['id']} · v{spec['revision']}\n{spec['endpoint']}"
            if action == "enable":
                detail += "\n" + info.text()
            if QMessageBox.question(dialog, title, detail, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                change(host.db, spec, action)
                refresh()
        except (ValueError, OSError, DatabaseError) as exc:
            QMessageBox.warning(dialog, t("Manage extensions"), str(exc))

    layout.addWidget(ActionGrid([button(t("Install or update…"), lambda: run("install")),
                                 button(t("Enable / disable"), lambda: run("toggle")),
                                 button(t("Remove"), lambda: run("remove")),
                                 button(t("Close"), dialog.accept)], columns=2))
    refresh()
    dialog.resize(min(510, host.screen().availableGeometry().width()-32), 340)
    dialog.exec()
    dialog.deleteLater()
