"""Saved Internet radio stations and song bookmarks."""
import re
from html.parser import HTMLParser
from sqlite3 import IntegrityError
from socket import gaierror
from ssl import SSLCertVerificationError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QInputDialog, QLineEdit, QListWidget, QListWidgetItem
from PySide6.QtCore import Qt

from .ui import CheckBox, button, label, stack


def station_url(value):
    value = value.strip() if isinstance(value, str) else ""
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        parsed = None
    if (not parsed or parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or len(value) > 2048 or any(character.isspace() or ord(character) < 32 for character in value)
            or port == 0):
        raise ValueError("Enter an HTTP or HTTPS stream URL without credentials.")
    return urlunsplit(parsed._replace(fragment=""))


PLAYLIST_SUFFIXES = (".pls", ".m3u", ".m3u8")


from . import connectivity


class AudioLinks(HTMLParser):
    """Read only explicit media references. Never run scripts or load linked pages."""
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.links = []
        self.audio = False

    def handle_endtag(self, tag):
        if tag == "audio":
            self.audio = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "audio":
            self.audio = True
        if tag == "audio" or (tag == "source" and self.audio):
            value = attrs.get("src")
        elif tag == "meta" and attrs.get("property") in ("og:audio", "og:audio:url", "og:audio:secure_url"):
            value = attrs.get("content")
        elif tag == "a" and (attrs.get("href") or "").split("?")[0].lower().endswith(PLAYLIST_SUFFIXES):
            value = attrs.get("href")
        else:
            return
        if not value or len(self.links) >= 10:
            return
        try:
            url = station_url(urljoin(self.base, value.strip()))
        except ValueError:
            return
        if url != self.base and url not in self.links:
            self.links.append(url)


class StationRedirect(HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        connectivity.require_network()
        return super().redirect_request(req, fp, code, msg, headers, station_url(newurl))


def stream_candidates(url, open_url=None, *, inspect=False, probe_only=False, page=False):
    """Resolve a station playlist, including links without a file extension."""
    is_playlist = urlsplit(url).path.casefold().endswith(PLAYLIST_SUFFIXES)
    if not is_playlist and not inspect and not probe_only:
        return [url]
    opener = open_url or build_opener(StationRedirect()).open
    method = "HEAD" if probe_only else "GET"
    request = Request(url, headers={"User-Agent": "Stoctave music player"}, method=method)
    try:
        connectivity.require_network()
        with opener(request, timeout=5) as reply:
            resolved = station_url(reply.geturl())
            content = reply.headers.get_content_type()
            if content in ("text/html", "application/xhtml+xml"):
                if page and not probe_only:
                    parser = AudioLinks(resolved)
                    parser.feed(reply.read(262144).decode("utf-8", "replace"))
                    if parser.links:
                        return parser.links
                raise ValueError("This address opens a web page. Enter the station’s audio or playlist URL.")
            playlist_type = content in ("audio/x-scpls", "audio/x-mpegurl", "audio/mpegurl",
                                        "application/vnd.apple.mpegurl", "application/x-mpegurl",
                                        "application/pls+xml")
            if probe_only or not (is_playlist or playlist_type or content == "text/plain"):
                return [url if page else resolved]
            data = reply.read(65537)
    except HTTPError as error:
        with error:
            if probe_only and error.code in (405, 501):
                return stream_candidates(url, opener, inspect=True)
            if error.code == 407:
                raise ValueError("The network proxy requires sign-in for this station.") from None
            if error.code in (401, 403):
                raise ValueError(f"The station or network refused access (HTTP {error.code}).") from None
            raise ValueError(f"The station returned HTTP {error.code}.") from None
    except URLError as error:
        if isinstance(error.reason, SSLCertVerificationError):
            raise ValueError("The station’s HTTPS certificate could not be verified.") from None
        if isinstance(error.reason, gaierror):
            raise ValueError("The station’s hostname could not be resolved.") from None
        if isinstance(error.reason, TimeoutError):
            raise ValueError("The station did not respond in time.") from None
        if isinstance(error.reason, ConnectionRefusedError):
            raise ValueError("The station server refused the connection.") from None
        raise ValueError("The station server could not be reached.") from None
    except TimeoutError:
        raise ValueError("The station did not respond in time.") from None
    if len(data) > 65536:
        raise ValueError("The station playlist is too large.")
    lines = data.decode("utf-8-sig", errors="replace").splitlines()
    if any(line.lstrip().startswith("#EXT-X-") for line in lines):
        return [resolved]
    if lines and lines[0].strip().casefold() == "[playlist]":
        files = [match[1] for line in lines if (match := re.match(r"(?i)File[0-9]+\s*=\s*(.+)", line.strip()))]
    else:
        files = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
    candidates = []
    for item in files:
        item = item.strip()
        if any(char in item for char in "<>"):
            continue
        try:
            candidate = station_url(urljoin(resolved, item))
        except ValueError:
            continue
        if candidate not in candidates and candidate != resolved:
            candidates.append(candidate)
        if len(candidates) == 5:
            break
    if not candidates:
        raise ValueError("This station playlist has no playable URLs.")
    return candidates


def ask_station(host, *, saved=False):
    from .lookup import choose, fetch

    dialog = QDialog(host)
    dialog.setWindowTitle(host.text("Open radio link"))
    form = QFormLayout(dialog)
    address = QLineEdit()
    address.setMaxLength(2048)
    form.addRow(host.text("Station link"), address)
    inspect = CheckBox(host.text("Find audio links on this page"))
    form.addRow(inspect)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    dialog.resize(min(420, host.screen().availableGeometry().width()-32), dialog.sizeHint().height())
    accepted = dialog.exec()
    dialog.deleteLater()
    if not accepted:
        return None
    try:
        url = station_url(address.text())
    except ValueError as exc:
        host.notify(str(exc))
        return None
    if inspect.isChecked():
        urls = fetch(host, host.text("Station link"), lambda stop: stream_candidates(url, inspect=True, page=True))
        if not urls:
            return None
        index = choose(host, "Choose a stream", urls) if len(urls) > 1 else 0
        if index is None:
            return None
        url = urls[index]
    name = urlsplit(url).hostname
    if saved:
        value, accepted = QInputDialog.getText(host, host.text("Save station"), host.text("Station name"), text=name)
        if not accepted:
            return None
        name = " ".join(value.split())[:150] or name
    return host.db.station(url, name, saved=saved)


def edit_station(host, track):
    dialog = QDialog(host)
    dialog.setWindowTitle(host.text("Edit station…"))
    form = QFormLayout(dialog)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    name = QLineEdit(track.title)
    name.setMaxLength(150)
    address = QLineEdit(track.path if track.path.startswith(("http://", "https://")) else "")
    directory, alternate = host.db.station_links(track.id)
    backup = QLineEdit(alternate)
    for caption, field in (("Station name", name), ("Stream URL", address), ("Backup URL", backup)):
        form.addRow(host.text(caption), field)
    favorite = CheckBox(host.text("Pin to favorites"))
    favorite.setChecked(bool(track.favorite))
    form.addRow(favorite)
    if directory:
        note = label(host.text("Changing the stream address disconnects directory updates."), "muted")
        note.setWordWrap(True)
        form.addRow(note)
    error = label("", "muted")
    error.setWordWrap(True)
    form.addRow(error)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    def save():
        try:
            host.db.edit_station(track.id, name.text(), address.text(), backup.text(), favorite.isChecked())
        except ValueError as exc:
            error.setText(host.text(str(exc)))
        except IntegrityError:
            error.setText(host.text("Another station already uses that address."))
        else:
            dialog.accept()
    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    dialog.resize(min(480, host.screen().availableGeometry().width()-32), dialog.sizeHint().height())
    accepted = dialog.exec()
    dialog.deleteLater()
    return accepted


def radio_bookmarks(host):
    dialog = QDialog(host)
    dialog.setWindowTitle(host.text("Radio bookmarks"))
    dialog.resize(520, 325)
    layout = stack(dialog, margins=15, spacing=8)
    listing = QListWidget()
    bookmarks = host.db.query("""SELECT b.title,b.artist,s.name FROM radio_bookmarks b
        JOIN radio_stations s ON s.id=b.station ORDER BY heard_at DESC LIMIT 400""")
    listing.addItems([" · ".join(filter(None, row)) for row in bookmarks])
    listing.setSelectionMode(QListWidget.SelectionMode.NoSelection)
    layout.addWidget(listing)
    layout.addWidget(button(host.text("Close"), dialog.accept))
    dialog.exec()


def catalog_station(catalog, result):
    key, name, _, links = result
    addresses = []
    for link in links:
        try:
            addresses.append(station_url(link))
        except ValueError:
            continue
    if addresses:
        return catalog.station(addresses[0], name, directory_id=key,
                               alternate=addresses[1] if len(addresses) > 1 else "")
    return None
