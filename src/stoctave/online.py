"""On-demand public metadata providers. This module makes no requests on import."""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from email.utils import parsedate_to_datetime
from threading import Lock
from ssl import SSLCertVerificationError
from time import monotonic, time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID
from .identity import APP_AGENT
from . import connectivity

RADIO_BROWSER = "https://all.api.radio-browser.info"
RADIO_FALLBACK = "https://de1.api.radio-browser.info"
INTERVAL = {"MusicBrainz": 1.1, "Cover Art Archive": 1.1, "LRCLIB": 1.1, "Radio Browser": 1.1, "Audius": 1.0,
            "AcoustID": 1.0}
HOSTS = {"musicbrainz.org", "coverartarchive.org", "lrclib.net", "archive.org", "de1.api.radio-browser.info", "all.api.radio-browser.info", "api.audius.co"}

class LookupError(ValueError):
    pass


class NetworkDisabled(LookupError):
    """The network policy blocked this request before transmission."""


class Rejected(LookupError):
    def __init__(self, message, *, status=0, delay=0, unconfirmed=False):
        super().__init__(message)
        self.status = status
        self.delay = delay
        self.unconfirmed = unconfirmed


class ProviderRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        connectivity.require_network()
        if req.data is not None:
            raise LookupError("The provider redirected a private request.")
        target = urlsplit(newurl)
        archive = target.hostname == "archive.org" or (target.hostname or "").endswith(".archive.org")
        if not (target.hostname in HOSTS or archive) or target.scheme not in ("http", "https"):
            raise LookupError("The provider redirected to an unexpected address.")
        if target.scheme == "http":
            if not archive:
                raise LookupError("The provider redirected to an insecure address.")
            newurl = urlunsplit(target._replace(scheme="https"))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def online_client(host):
    if not hasattr(host, "online_client"):
        host.online_client = OnlineClient()
    return host.online_client


def retry_delay(header, provider):
    if header and header.isdecimal() and len(header) < 8:
        return min(int(header), 3600)
    if header:
        try:
            return max(0, min(3600, parsedate_to_datetime(header).timestamp() - time()))
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return 2.5 if provider == "MusicBrainz" else 10


class OnlineClient:
    def __init__(self, open_url=None):
        self.open_url = open_url or build_opener(ProviderRedirect()).open
        self.locks = {provider: Lock() for provider in INTERVAL}
        self.cache_lock = Lock()
        self.not_before = {}
        self.cache = OrderedDict()
        self.cache_size = 0

    def cached(self, url):
        with self.cache_lock:
            previous = self.cache.pop(url, None)
            if previous:
                expiry, payload = previous
                if expiry > monotonic():
                    self.cache[url] = previous
                    return payload
                self.cache_size -= len(payload)
        return None

    def remember(self, url, payload):
        with self.cache_lock:
            self.cache[url] = monotonic() + 600, payload
            self.cache_size += len(payload)
            while len(self.cache) > 24 or self.cache_size > 8_388_608:
                _, (_, evicted) = self.cache.popitem(last=False)
                self.cache_size -= len(evicted)

    def request(self, provider, url, canceled, *, limit=1_048_576, cache=True, body=None):
        connectivity.require_network()
        cache = cache and body is None
        deadline = monotonic() + 15
        lock = self.locks[provider]
        while not canceled.is_set() and monotonic() < deadline:
            if lock.acquire(timeout=.05):
                break
        else:
            raise LookupError("Lookup canceled or timed out.")
        try:
            if cache and (payload := self.cached(url)) is not None:
                return payload
            accept = "image/*" if provider == "Cover Art Archive" else "application/json"
            request = Request(url, data=body, headers={"User-Agent": APP_AGENT, "Accept": accept})
            request_timeout = 7 if provider in ("Audius", "Radio Browser") else 5
            for attempt in range(2):
                now = monotonic()
                delay = max(0, self.not_before.get(provider, 0) - now)
                if now + delay >= deadline:
                    raise LookupError(f"{provider} asked the player to wait before trying again.")
                if canceled.wait(delay):
                    raise LookupError("Lookup canceled.")
                self.not_before[provider] = monotonic() + INTERVAL[provider]
                try:
                    connectivity.results[provider] = "Check failed or interrupted"
                    payload = self.read_response(request, canceled, deadline, request_timeout, limit)
                except HTTPError as error:
                    with error:
                        if error.code in (429, 503):
                            delay = max(INTERVAL[provider], retry_delay(error.headers.get("Retry-After"), provider))
                            self.not_before[provider] = monotonic() + delay
                            if attempt == 0 and delay <= 3 and self.not_before[provider] < deadline:
                                continue
                            raise LookupError(f"{provider} is busy. Try again later.") from None
                        if error.code == 404:
                            raise LookupError(f"{provider} has no result for this selection.") from None
                        raise LookupError(f"{provider} returned HTTP {error.code}.") from None
                except OSError as error:
                    if isinstance(getattr(error, "reason", error), SSLCertVerificationError):
                        raise LookupError(f"The HTTPS certificate for {provider} could not be verified.") from None
                    raise LookupError(f"Could not reach {provider}. Check the connection and try again.") from None
                connectivity.results[provider] = "Reached"
                if cache:
                    self.remember(url, payload)
                return payload
        finally:
            lock.release()

    def read_response(self, request, canceled, deadline, timeout, limit):
        connectivity.require_network()
        with self.open_url(request, timeout=max(.1, min(timeout, deadline - monotonic()))) as response:
            chunks = bytearray()
            while not canceled.is_set() and monotonic() < deadline:
                chunk = response.read1(min(32768, limit + 1 - len(chunks)))
                if not chunk:
                    return bytes(chunks)
                chunks.extend(chunk)
                if len(chunks) > limit:
                    raise LookupError("The provider returned more data than the player can preview.")
        raise LookupError("Lookup canceled or timed out.")

    def data(self, provider, url, canceled, *, cache=True, body=None):
        try:
            return json.loads(self.request(provider, url, canceled, cache=cache, body=body))
        except (UnicodeError, json.JSONDecodeError):
            raise LookupError(f"{provider} returned an unreadable result.") from None

    @staticmethod
    def recording_url(track):
        def literal(value):
            return '"' + re.sub(r'([\\"])', r'\\\1', value[:150]) + '"'

        query = "recording:" + literal(track.title)
        if track.artist:
            query += " AND artist:" + literal(track.artist.replace(" · ", " "))
        if track.album:
            query += " OR (recording:" + literal(track.title) + " AND release:" + literal(track.album) + ")"
        return "https://musicbrainz.org/ws/2/recording/?" + urlencode({"query": query, "limit": 12, "fmt": "json"})

    def recordings(self, track, canceled, *, cache=True, confirmed_miss=None):
        data = self.data("MusicBrainz", self.recording_url(track), canceled, cache=cache)
        if not isinstance(data, dict) or not isinstance(data.get("recordings"), list):
            raise LookupError("MusicBrainz did not return a recording list.")
        if not data["recordings"] and confirmed_miss is not None and not canceled.is_set():
            confirmed_miss()
        return recording_choices(data, track)

    def recording_releases(self, identity, track, canceled):
        identity = str(UUID(identity))
        url = f"https://musicbrainz.org/ws/2/recording/{identity}?inc=artist-credits%2Breleases&fmt=json"
        data = self.data("MusicBrainz", url, canceled)
        return recording_choices({"recordings": [data]}, track)

    def cover(self, release, canceled):
        try:
            release = str(UUID(release))
        except (ValueError, TypeError, AttributeError):
            raise LookupError("The selected edition has no valid release ID.") from None
        return self.request("Cover Art Archive", f"https://coverartarchive.org/release/{release}/front-500",
                            canceled, limit=2_097_152)

    def lyrics(self, track, canceled):
        params = {"track_name": track.title[:150]}
        if track.artist:
            params["artist_name"] = track.artist[:150]
        url = "https://lrclib.net/api/search?" + urlencode(params)
        return lyric_choices(self.data("LRCLIB", url, canceled, cache=False), track)

    def radio_data(self, path, canceled, *, cache=True):
        try:
            return self.data("Radio Browser", RADIO_BROWSER + path, canceled, cache=cache)
        except LookupError:
            if canceled.is_set() or self.not_before.get("Radio Browser", 0) - monotonic() > 1.1:
                raise
        return self.data("Radio Browser", RADIO_FALLBACK + path, canceled, cache=cache)

    def stations(self, criteria, canceled):
        params = {key: text_field(value, 100) for key, value in criteria.items()
                  if key in ("name", "country", "language", "tag") and value.strip()}
        params.update(hidebroken="true", limit=25, order="clickcount", reverse="true")
        data = self.radio_data("/json/stations/search?" + urlencode(params), canceled)
        matches = []
        for row in data[:25] if isinstance(data, list) else []:
            if not isinstance(row, dict):
                continue
            name = text_field(row.get("name"), 150)
            try:
                key = str(UUID(row["stationuuid"]))
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            if name:
                caption = " · ".join(filter(None, (name, text_field(row.get("country")), text_field(row.get("language")),
                                                    text_field(row.get("codec")))))
                urls = tuple(dict.fromkeys(url for field in ("url_resolved", "url")
                                           if isinstance(url := row.get(field), str) and 0 < len(url) <= 2048))
                matches.append((key, name, caption, urls))
        return matches

    def station_stream(self, key, canceled):
        try:
            key = str(UUID(key))
        except (ValueError, TypeError, AttributeError):
            raise LookupError("The station has no valid directory reference.") from None
        reply = self.radio_data("/json/url/" + key, canceled, cache=False)
        if not isinstance(reply, dict) or not reply.get("url") or reply.get("ok") is False:
            raise LookupError("Radio Browser could not resolve this station.")
        return reply["url"]


def text_field(value, limit=250):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def integer(value):
    return value if type(value) is int and 0 <= value <= 86_400_000 else 0


def credit(values):
    if not isinstance(values, list):
        return ""
    names = []
    for item in values[:8]:
        if isinstance(item, dict):
            artist = item.get("artist")
            name = text_field(item.get("name") or (artist.get("name") if isinstance(artist, dict) else ""))
            if name:
                names.append(name)
    return " · ".join(names)[:250]


def recording_choices(data, track):
    matches = []
    rows = data.get("recordings") if isinstance(data, dict) else None
    for recording in rows[:12] if isinstance(rows, list) else []:
        if not isinstance(recording, dict):
            continue
        title = text_field(recording.get("title"))
        artist = credit(recording.get("artist-credit"))
        length = integer(recording.get("length"))
        releases = recording.get("releases")
        try:
            recording_id = str(UUID(recording.get("id")))
        except (ValueError, TypeError, AttributeError):
            recording_id = None
        for release in releases[:15] if isinstance(releases, list) else []:
            if not isinstance(release, dict):
                continue
            try:
                key = str(UUID(release["id"]))
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
            album = text_field(release.get("title"))
            release_artist = credit(release.get("artist-credit"))
            date = text_field(release.get("date"))
            score = (album.casefold() != track.album.casefold(),
                     abs(length - track.duration) if length and track.duration else 86_400_000,
                     -integer(recording.get("score")))
            fields = {"title": title, "artist": artist, "album": album, "album_artist": release_artist,
                      "recording_id": recording_id, "duration": length,
                      "year": date[:4] if re.match(r"^[1-9][0-9]{3}", date) else ""}
            caption = " · ".join(part for part in (title, artist, album, date, text_field(release.get("country")),
                                                  text_field(release.get("disambiguation")), key[:8]) if part)
            if recording_id:
                caption += " · MBID " + recording_id[:8]
            if length:
                caption += f" · {length/1000:.1f} s"
            matches.append((score, key, caption, fields))
    return [(key, caption, fields) for _, key, caption, fields in sorted(matches, key=lambda item: item[0])[:8]]


def lyric_choices(data, track):
    results = []
    for item in data[:20] if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        synced = item.get("syncedLyrics")
        plain = item.get("plainLyrics")
        value = synced if isinstance(synced, str) and synced.strip() else plain
        if item.get("instrumental") is True and not value:
            value = "Instrumental"
        if not isinstance(value, str) or not value.strip() or len(value) > 150_000:
            continue
        duration = item.get("duration")
        duration = round(duration) if type(duration) in (int, float) and 0 < duration < 86_400 else 0
        album = text_field(item.get("albumName"))
        caption = " · ".join(part for part in (text_field(item.get("trackName")), text_field(item.get("artistName")),
                                                 album, f"{duration // 60}:{duration % 60:02d}" if duration else "") if part)
        score = (abs(duration * 1000 - track.duration) if duration and track.duration else 86_400_000,
                 album.casefold() != track.album.casefold(), value != synced)
        results.append((score, caption, value))
    return [(caption, value) for _, caption, value in sorted(results, key=lambda item: item[0])[:8]]
