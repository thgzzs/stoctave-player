"""OpenSubsonic requests and stable music-server references."""
from __future__ import annotations

import hashlib
import json
import secrets
from http.client import HTTPException
from itertools import islice
from time import monotonic
from urllib.error import HTTPError, URLError
from socket import gaierror
from ssl import SSLCertVerificationError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .online import LookupError, APP_AGENT, NetworkDisabled, Rejected, retry_delay

from . import connectivity


SERVER_PAGE = 40
BITRATES = (0, 96, 128, 192, 256, 320)


def bitrate_for(catalog, profile_id):
    value = catalog.setting("stream_kbps:" + profile_id, 0)
    return value if type(value) is int and value in BITRATES else 0


API_VERSIONS = ("1.16.1", "1.16.0", "1.15.0", "1.14.0", "1.13.0")
ALBUM_LISTS = {"Albums": "alphabeticalByName", "Recently added": "newest", "Most played": "frequent",
               "Favorite albums": "starred", "Genre": "byGenre"}
BROWSE_VIEWS = ("Albums", "Recently added", "Most played", "Favorite albums", "Genres")
OPTIONAL_VIEWS = frozenset((*BROWSE_VIEWS[1:], "Genre"))


class UnsupportedBrowse(LookupError):
    pass


def server_url(value):
    try:
        parts = urlsplit(value.strip())
        port = parts.port
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.query or parts.fragment
                or any(ch.isspace() or ch == "\\" for ch in value.strip())
                or port == 0):
            raise ValueError
    except ValueError:
        raise LookupError("Enter a server address such as https://music.example.org.") from None
    return urlunsplit(parts._replace(path=parts.path.rstrip("/")))


def server_items(data, key):
    if isinstance(data, dict) and isinstance(items := data.get(key), list):
        return [item for item in items if isinstance(item, dict)
                and isinstance(key := item.get("id"), str) and 0 < len(key) <= 500]
    return []


def remote_text(data, key, default="", *, size=500):
    value = data.get(key)
    return value[:size] if isinstance(value, str) else default


def remote_number(data, key, maximum):
    value = data.get(key)
    return min(maximum, max(0, value)) if type(value) is int else 0


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        # A redirect cannot reuse the authenticated URL at a different endpoint.
        return None


class Subsonic:
    def __init__(self, profile, password, opener=None):
        self.profile = profile
        self.password = password
        self.opener = opener
        self.version = API_VERSIONS[0]
        self.ready = False
        self.server_type = ""
        self.extensions = {}
        self.artist_index_mode = False
        self.unavailable_views = set()
        self.capabilities = {}
        self.last_result = "Not checked"

    def url(self, endpoint, *, api=None, **fields):
        params = dict(v=api or self.version, c="Stoctave", f="json", **fields)
        if endpoint != "getOpenSubsonicExtensions":
            salt = secrets.token_hex(16)
            token = hashlib.md5((self.password + salt).encode(), usedforsecurity=False).hexdigest()
            params.update(u=self.profile.username, t=token, s=salt)
        address = server_url(self.profile.url)
        return f"{address}/rest/{endpoint}.view?{urlencode(params, doseq=True)}"

    def stream(self, key, kbps=0):
        if kbps and kbps in BITRATES:
            return self.url("stream", id=key, maxBitRate=kbps, format="mp3")
        return self.url("stream", id=key, format="raw")

    def scrobble(self, key, started_at_ms, canceled):
        # Never put a credential or submission in the URL. A notification
        # carries no listen timestamp and is never retried.
        fields = {"id": key, "submission": "false" if started_at_ms is None else "true"}
        if started_at_ms is not None:
            fields["time"] = started_at_ms
        try:
            self.request("scrobble", canceled, form=True, **fields)
        except (Rejected, NetworkDisabled):
            raise
        except LookupError:
            raise Rejected("Music server did not confirm the listen.", unconfirmed=True) from None

    def request(self, endpoint, canceled, *, cover=False, form=False, **fields):
        connectivity.require_network()
        try:
            reply = self._request(endpoint, canceled, cover=cover, form=form, **fields)
        except LookupError as error:
            status = getattr(error, "status", 0)
            if isinstance(error, UnsupportedBrowse) or status in (404, 405, 501):
                self.capabilities[endpoint] = "Unavailable"
                self.last_result = "Reached · action unsupported"
            elif status in (401, 403) or "sign-in" in str(error):
                self.last_result = "Reached · sign in or check permissions"
            else:
                self.last_result = "Request failed · check server and retry"
            raise
        if endpoint in connectivity.OPERATIONS:
            self.capabilities[endpoint] = "Supported"
        self.last_result = "Reached" if endpoint == "getOpenSubsonicExtensions" else "Reached · signed in"
        return reply

    def _request(self, endpoint, canceled, *, cover=False, form=False, **fields):
        deadline = monotonic() + (5 if endpoint == "scrobble" else 12)
        candidates = list(API_VERSIONS[API_VERSIONS.index(self.version):])
        for position, api in enumerate(candidates):
            reply = self.read(endpoint, canceled, deadline, api=api, cover=cover, form=form, **fields)
            if cover or reply.get("status") == "ok":
                if endpoint != "getOpenSubsonicExtensions" and API_VERSIONS.index(api) > API_VERSIONS.index(self.version):
                    self.version = api
                return reply
            failure = reply.get("error", {})
            code = failure.get("code") if isinstance(failure, dict) else None
            if code == 30:
                reported = reply.get("version")
                if reported in candidates[position + 1:]:
                    candidates[position + 1:] = candidates[candidates.index(reported):]
                continue
            if endpoint == "scrobble":
                if reply.get("status") != "failed" or type(code) is not int:
                    raise Rejected("Unconfirmed server response.", unconfirmed=True)
                if code in (40, 41, 42, 43, 44):
                    raise Rejected("Music server sign-in required.", status=401)
                if code == 50:
                    raise Rejected("Music server permission denied.", status=403)
                if code == 70:
                    raise Rejected("Music server track unavailable.", status=410)
                if code == 0:
                    message = remote_text(failure, "message", size=200).casefold()
                    if not any(word in message for word in ("unsupported", "not supported", "not implemented", "unknown method")):
                        raise Rejected("Music server rejected this attempt.")
                raise Rejected("Music server submission unsupported.", status=405)
            if code == 20:
                raise LookupError("This music server requires a newer Subsonic API. Check the server’s compatibility settings.")
            if code in (40, 41, 42, 43, 44, 50):
                raise LookupError("The music server rejected the sign-in or access to this item.")
            if code == 70:
                raise LookupError("This item is no longer available on the music server.")
            message = remote_text(failure, "message", size=200).casefold() if isinstance(failure, dict) else ""
            if endpoint in connectivity.OPERATIONS and code == 0 and any(
                    note in message for note in ("not implemented", "not supported", "unsupported", "unknown method")):
                raise UnsupportedBrowse("This view is unavailable on this music server.")
            raise LookupError("The music server could not complete the request.")
        if endpoint == "scrobble":
            raise Rejected("Music server API version unsupported.", status=405)
        raise LookupError("The music server does not support Subsonic 1.13.0 or newer. Upgrade the server to use token sign-in.")

    def probe(self, canceled, *, extensions=False):
        if not self.ready:
            reply = self.request("ping", canceled)
            self.server_type = remote_text(reply, "type").casefold()
            self.ready = True
        if extensions:
            try:
                reply = self.request("getOpenSubsonicExtensions", canceled)
            except LookupError:
                return self.extensions
            advertised = reply.get("openSubsonicExtensions")
            if isinstance(advertised, list):
                self.extensions = {item["name"]: tuple(number for number in item["versions"] if type(number) is int)
                                   for item in advertised[:64] if isinstance(item, dict)
                                   and isinstance(item.get("name"), str) and isinstance(item.get("versions"), list)}
        return self.extensions

    def lyrics(self, track, canceled):
        from .lyrics import parse_lyrics

        extensions = self.extensions or self.probe(canceled, extensions=True)
        if 1 in extensions.get("songLyrics", ()) or 2 in extensions.get("songLyrics", ()):
            reply = self.request("getLyricsBySongId", canceled, id=track.remote_id).get("lyricsList")
            entries = reply.get("structuredLyrics") if isinstance(reply, dict) else None
            candidates = []
            for entry in entries[:12] if isinstance(entries, list) else ():
                if not isinstance(entry, dict) or not isinstance(lines := entry.get("line"), list):
                    continue
                offset = entry.get("offset", 0)
                if type(offset) is not int or abs(offset) > 3_600_000:
                    offset = 0
                words = []
                for line in lines[:2000]:
                    if not isinstance(line, dict) or not (value := remote_text(line, "value", size=500).strip()):
                        continue
                    value = " ".join(value.splitlines())
                    if entry.get("synced") is True:
                        start = line.get("start")
                        if type(start) is not int or not 0 <= start <= 86_400_000:
                            continue
                        seconds, ms = divmod(max(0, start - offset), 1000)
                        minutes, seconds = divmod(seconds, 60)
                        value = f"[{minutes:02d}:{seconds:02d}.{ms:03d}]{value}"
                    words.append(value)
                if words:
                    caption = " · ".join(filter(None, (self.profile.name,
                        remote_text(entry, "displayTitle") or track.title,
                        remote_text(entry, "lang", size=20))))
                    candidates.append((caption, "\n".join(words)))
            if candidates:
                return candidates
        if track.artist and track.title:
            reply = self.request("getLyrics", canceled, artist=track.artist, title=track.title).get("lyrics")
            if isinstance(reply, dict) and (words := remote_text(reply, "value", size=100_000)) and parse_lyrics(words):
                # A legacy endpoint can return a partial match. Reject a conflicting returned identity.
                if all(not (tag := remote_text(reply, field)) or tag.strip().casefold() == expected.strip().casefold()
                       for field, expected in (("artist", track.artist), ("title", track.title))):
                    return [(f"{self.profile.name} · {track.title}", words)]
        return []

    def read(self, endpoint, canceled, deadline, *, api, cover=False, form=False, **fields):
        limit = 1024 * 1024 if cover else 8 * 1024 * 1024
        if endpoint == "scrobble":
            limit = 65_536
        if canceled.is_set():
            raise LookupError("Music server request canceled.")
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise LookupError("The music server did not respond in time.")
        url = self.url(endpoint, api=api, **fields)
        if form:
            parts = urlsplit(url)
            request = Request(urlunsplit(parts._replace(query="")), data=parts.query.encode("ascii"),
                              headers={"User-Agent": APP_AGENT, "Content-Type": "application/x-www-form-urlencoded"})
        else:
            request = Request(url, headers={"User-Agent": APP_AGENT})
        try:
            open_url = self.opener or build_opener(NoRedirect()).open
            connectivity.require_network()
            with open_url(request, timeout=min(6, remaining)) as response:
                data = bytearray()
                while not canceled.is_set():
                    if monotonic() >= deadline:
                        raise LookupError("The music server did not respond in time.")
                    block = response.read(min(65536, limit + 1 - len(data)))
                    if not block:
                        break
                    data.extend(block)
                    if len(data) > limit:
                        raise LookupError("The music server response is too large.")
        except HTTPError as error:
            status = error.code
            error.close()
            if endpoint == "scrobble":
                delay = retry_delay(error.headers.get("Retry-After"), "Subsonic") if status in (429, 503) else 0
                raise Rejected("Music server submission failed.", status=status, delay=delay,
                               unconfirmed=status == 408 or status >= 500 and status not in (501, 503)) from None
            if status in (401, 403):
                raise LookupError("The music server rejected the sign-in.") from None
            if endpoint in connectivity.OPERATIONS and status in (404, 405, 501):
                raise UnsupportedBrowse("This view is unavailable on this music server.") from None
            if status in (408, 429, 500, 502, 503, 504):
                raise LookupError("The music server is temporarily unavailable. Try again later.") from None
            if 300 <= status < 400:
                raise LookupError("Use the music server’s final address. The server redirected this request.") from None
            raise LookupError("The music server could not complete the request.") from None
        except LookupError:
            raise
        except (OSError, HTTPException, ValueError) as error:
            if endpoint == "scrobble":
                reason = error.reason if isinstance(error, URLError) else error
                unsent = isinstance(reason, (gaierror, ConnectionRefusedError, SSLCertVerificationError))
                raise Rejected("Music server unreachable.", unconfirmed=not unsent) from None
            raise LookupError("The music server could not be reached. Check its address and connection.") from None
        if canceled.is_set():
            raise LookupError("Music server request canceled.")
        if cover:
            return bytes(data)
        try:
            payload = json.loads(data)["subsonic-response"]
            if not isinstance(payload, dict):
                raise ValueError
            return payload
        except (ValueError, TypeError, KeyError):
            raise LookupError("The address did not return a valid OpenSubsonic response.") from None

    def browse(self, canceled, category, offset=0, *, key="", query=""):
        count = SERVER_PAGE + 1
        if category in ALBUM_LISTS or category == "Genres":
            if category in self.unavailable_views:
                raise UnsupportedBrowse("This view is unavailable on this music server.")
            try:
                if category == "Genres":
                    page = self.request("getGenres", canceled).get("genres")
                    genres = page.get("genre") if isinstance(page, dict) else None
                    if not isinstance(genres, list):
                        return []
                    names = (value for genre in genres if isinstance(genre, dict)
                             and (value := remote_text(genre, "value").strip()))
                    return [{"id": name, "name": name} for name in islice(names, offset, offset + count)]
                fields = {"genre": key} if category == "Genre" else {}
                page = self.request("getAlbumList2", canceled, type=ALBUM_LISTS[category],
                                    size=count, offset=offset, **fields)
                return server_items(page.get("albumList2"), "album")
            except UnsupportedBrowse:
                if category in OPTIONAL_VIEWS:
                    self.unavailable_views.add(category)
                    if category == "Genre":
                        self.unavailable_views.add("Genres")
                raise
        if category == "Search":
            page = self.request("search3", canceled, query=query, artistCount=0, albumCount=0,
                                songCount=count, songOffset=offset)
            return server_items(page.get("searchResult3"), "song")
        if category == "Artists":
            if query or not self.artist_index_mode:
                page = self.request("search3", canceled, query=query, artistCount=count, artistOffset=offset,
                                    albumCount=0, songCount=0)
                matches = server_items(page.get("searchResult3"), "artist")
                if matches or query or offset:
                    return matches
            # Some legacy servers require a nonempty search3 query, even for their artist index.
            reply = self.request("getArtists", canceled).get("artists")
            groups = reply.get("index") if isinstance(reply, dict) else None
            if not isinstance(groups, list):
                return []
            self.artist_index_mode = True
            artist_index = (item for group in groups for item in server_items(group, "artist"))
            return list(islice(artist_index, offset, offset + count))
        if category == "Artist":
            page = self.request("getArtist", canceled, id=key)
            return server_items(page.get("artist"), "album")[offset:offset + count]
        page = self.request("getAlbum", canceled, id=key).get("album")
        return server_items(page, "song")[offset:offset + count]
