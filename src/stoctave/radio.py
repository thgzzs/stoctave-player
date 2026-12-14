"""Saved Internet radio stations and song bookmarks."""
import re
from socket import gaierror
from ssl import SSLCertVerificationError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QInputDialog, QLineEdit, QListWidget, QListWidgetItem
from PySide6.QtCore import Qt

from .ui import button, label, stack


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


class StationRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        connectivity.require_network()
        return super().redirect_request(req, fp, code, msg, headers, station_url(newurl))


def stream_candidates(url, open_url=None, *, inspect=False, probe_only=False):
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
            if content == "text/html":
                raise ValueError("This address opens a web page. Enter the station’s audio or playlist URL.")
            playlist_type = content in ("audio/x-scpls", "audio/x-mpegurl", "audio/mpegurl",
                                        "application/vnd.apple.mpegurl", "application/x-mpegurl",
                                        "application/pls+xml")
            if probe_only or not (is_playlist or playlist_type or content == "text/plain"):
                return [resolved]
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
    caption = host.text("Enter a direct audio stream or station playlist URL (HTTP or HTTPS).")
    value, accepted = QInputDialog.getText(host, host.text("Open stream URL"), caption)
    if not accepted:
        return None
    try:
        url = station_url(value)
    except ValueError as exc:
        host.notify(str(exc))
        return None
    name = urlsplit(url).hostname
    if name in ("zeno.fm", "www.zeno.fm") and urlsplit(url).path.startswith("/radio/"):
        host.notify("For Zeno, paste the direct audio link from stream.zeno.fm.")
        return None
    if saved:
        value, accepted = QInputDialog.getText(host, host.text("Save station"), host.text("Station name"), text=name)
        if not accepted:
            return None
        name = " ".join(value.split())[:150] or name
    return host.db.station(url, name, saved=saved)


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
