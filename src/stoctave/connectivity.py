"""Process-wide network policy for the single player and its worker threads."""
from threading import Event

offline = Event()
OFFLINE = "Offline mode is on. Enable networking in Library settings to retry."
PROVIDERS = ("Wikimedia Commons", "MusicBrainz", "Cover Art Archive", "Radio Browser", "Audius", "LRCLIB", "AcoustID",
             "ListenBrainz", "GitHub")
OPERATIONS = {"getLyricsBySongId": "Timed lyrics", "getLyrics": "Lyrics", "getAlbumList2": "Albums",
              "getGenres": "Genres", "getPlaylists": "Read playlists", "createPlaylist": "Copy playlist",
              "scrobble": "History"}
results = {}


def require_network():
    if offline.is_set():
        from .online import NetworkDisabled
        raise NetworkDisabled(OFFLINE)


def set_offline(enabled):
    if enabled:
        offline.set()
    else:
        offline.clear()


def open_link(host, url):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    if offline.is_set():
        host.notify(OFFLINE)
        return
    QDesktopServices.openUrl(QUrl(url))


def report(clients):
    # Never interpolate server names, exceptions, account IDs, paths or URLs.
    lines = ["Network disabled by user" if offline.is_set() else "Network allowed",
             "Last contact by service"]
    lines.extend(f"{name} — {results.get(name, 'Not checked')}" for name in PROVIDERS)
    for i, client in enumerate(clients, 1):
        if client is None:
            lines.append(f"Server {i} — Not checked · connect to check capabilities")
            continue
        lines.append(f"Server {i} — {client.last_result}")
        lines.extend(f"  {title} — {client.capabilities.get(endpoint, 'Unknown')}"
                     for endpoint, title in OPERATIONS.items())
    return "\n".join(lines)


def diagnostics(host, parent):
    from PySide6.QtWidgets import QDialog, QPlainTextEdit
    from .lookup import fetch
    from .online import online_client
    from .server_browser import server_session
    from .ui import ActionGrid, ChoiceBox, button, label, stack

    dialog = QDialog(parent)
    dialog.setWindowTitle(host.text("Connection checks"))
    size = parent.screen().availableGeometry()
    dialog.resize(min(520, size.width()-32), min(550, size.height()-32))
    layout = stack(dialog, margins=16, spacing=10)
    info = label(host.text("Check one service at a time. A public service can be down while a local server still works."), "muted")
    info.setWordWrap(True)
    layout.addWidget(info)
    targets = ChoiceBox()
    targets.addItem("MusicBrainz")
    profiles = host.db.music_servers()
    for i, profile in enumerate(profiles, 1):
        targets.addItem(f"{host.text('Server')} {i} · {profile.name}")
    targets.addItem("Audius")
    targets.addItem("Radio Browser")
    layout.addWidget(targets)
    view = QPlainTextEdit()
    view.setReadOnly(True)
    layout.addWidget(view, 1)

    def refresh():
        view.setPlainText(report([host.server_clients.get(p) for p in profiles]))

    def check():
        index = targets.currentIndex()
        if index == len(profiles) + 1:
            fetch(host, "Audius", lambda stop: online_client(host).data(
                "Audius", "https://api.audius.co/v1/tracks/search?query=audius&limit=1&app_name=Stoctave",
                stop, cache=False))
        elif index == len(profiles) + 2:
            fetch(host, "Radio Browser", lambda stop: online_client(host).radio_data(
                "/json/stations/search?limit=1&hidebroken=true", stop, cache=False), timeout=20)
        elif index:
            profile = profiles[index - 1]
            client = server_session(host, profile)
            if client:
                fetch(host, "Music server", lambda stop: client.request("ping", stop))
        else:
            fetch(host, "MusicBrainz", lambda stop: online_client(host).data(
                "MusicBrainz", "https://musicbrainz.org/ws/2/recording?query=recording%3Amusic&limit=1&fmt=json",
                stop, cache=False), timeout=30)
        refresh()

    refresh()
    probe = button(host.text("Check connection"), check)
    probe.setEnabled(not offline.is_set())
    layout.addWidget(ActionGrid([probe, button(host.text("Close"), dialog.accept, style="flat")]))
    dialog.exec()
    dialog.deleteLater()


def retryable(message):
    """Only offer another attempt for temporary transport or service failures."""
    return not offline.is_set() and any(hint in message.lower() for hint in (
        "busy", "try again", "temporary", "temporarily", "timed out", "timeout", "did not respond in time",
        "could not reach", "connection", "unreachable", "http 5", "http 429"))
