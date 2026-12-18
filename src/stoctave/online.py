"""On-demand public metadata providers. This module makes no requests on import."""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from email.utils import parsedate_to_datetime
from math import ceil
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
            "AcoustID": 1.0, "Wikimedia Commons": 1.0}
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


def simplified_title(title):
    # Strip common filenames and edition suffixes only on a second pass.
    cleaned = re.sub(r"^\s*(?:\d{1,2}[-.])?\d{1,3}[ ._-]+", "", title)
    cleaned = re.sub(r"\s*(?:[([]|[-–—]\s+)(?:\d{4}\s+)?(?:re-?master|feat\.|ft\.|radio edit|deluxe).*",
                     "", cleaned, flags=re.I).strip()
    return cleaned or title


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

    def forget(self, url):
        with self.cache_lock:
            if old := self.cache.pop(url, None):
                self.cache_size -= len(old[1])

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
        music = provider == "MusicBrainz"
        deadline = monotonic() + (22 if music else 15)
        lock = self.locks[provider]
        while not canceled.is_set() and monotonic() < deadline:
            if lock.acquire(timeout=.05):
                break
        else:
            raise LookupError("Lookup canceled or timed out.")
        try:
            if cache and (payload := self.cached(url)) is not None:
                return payload
            image = provider == "Cover Art Archive" or (provider == "Wikimedia Commons" and
                                                      urlsplit(url).hostname in ("upload.wikimedia.org", "thumb.wikimedia.org"))
            accept = "image/*" if image else "application/json"
            request = Request(url, data=body, headers={"User-Agent": APP_AGENT, "Accept": accept})
            request_timeout = 7 if provider in ("Audius", "Radio Browser") else 5
            attempts = 3 if music else 2
            for attempt in range(attempts):
                now = monotonic()
                delay = max(0, self.not_before.get(provider, 0) - now)
                if now + delay >= deadline or (music and delay > 8):
                    raise LookupError(f"{provider} asked the player to wait. Try again in {ceil(delay)} seconds.")
                if canceled.wait(delay):
                    raise LookupError("Lookup canceled.")
                self.not_before[provider] = monotonic() + INTERVAL[provider]
                try:
                    connectivity.results[provider] = "Check failed or interrupted"
                    payload = self.read_response(request, canceled, deadline, request_timeout, limit)
                except HTTPError as error:
                    with error:
                        if error.code in (429, 503):
                            header = error.headers.get("Retry-After")
                            delay = max(INTERVAL[provider], retry_delay(header, provider))
                            if music and not header:
                                delay *= 2 ** attempt
                            connectivity.results[provider] = f"HTTP {error.code} · temporary refusal"
                            self.not_before[provider] = monotonic() + delay
                            if (attempt + 1 < attempts and delay <= (8 if music else 3)
                                    and self.not_before[provider] + 1 < deadline):
                                continue
                            if music or provider == "LRCLIB":
                                reason = "rate limited" if error.code == 429 else "temporarily unavailable"
                                raise LookupError(f"{provider} is busy (HTTP {error.code}, {reason}). "
                                                  f"Try again in {ceil(delay)} seconds. The search did not finish.") from None
                            raise LookupError(f"{provider} is busy. Try again later.") from None
                        connectivity.results[provider] = f"HTTP {error.code}"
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

    def data(self, provider, url, canceled, *, cache=True, body=None, limit=1_048_576):
        try:
            return json.loads(self.request(provider, url, canceled, cache=cache, body=body, limit=limit))
        except (UnicodeError, json.JSONDecodeError):
            self.forget(url)
            connectivity.results[provider] = "Unreadable response"
            raise LookupError(f"{provider} returned an unreadable result.") from None

    @staticmethod
    def recording_url(track, *, broad=False):
        def literal(value):
            return '"' + re.sub(r'([\\"])', r'\\\1', value[:150]) + '"'

        title = track.title.strip()
        if broad:
            title = simplified_title(title)
        query = "recording:" + literal(title)
        artist = track.artist.strip()
        if broad:
            artist = artist.split(" · ")[0]
        if artist:
            query += " AND artist:" + literal(artist.replace(" · ", " "))
        if track.album and not broad and artist:
            query = f"({query}) OR (recording:{literal(title)} AND release:{literal(track.album)})"
        return "https://musicbrainz.org/ws/2/recording?" + urlencode({"query": query, "limit": 12, "fmt": "json"})

    def recordings(self, track, canceled, *, cache=True, confirmed_miss=None):
        if not track.title.strip():
            raise LookupError("Enter a title with Edit MusicBrainz search.")
        urls = dict.fromkeys(self.recording_url(track, broad=wide) for wide in (False, True))
        if not cache:
            for url in urls:
                self.forget(url)
        found = False
        for url in urls:
            data = self.data("MusicBrainz", url, canceled, cache=cache)
            if not isinstance(data, dict) or not isinstance(data.get("recordings"), list):
                self.forget(url)
                raise LookupError("MusicBrainz did not return a recording list.")
            if choices := recording_choices(data, track):
                return choices
            self.forget(url)  # Only the opt-in, expiring database entry remembers misses.
            found |= bool(data["recordings"])
        if found:
            raise LookupError("MusicBrainz found recordings without a usable release. Try Edit MusicBrainz search.")
        if confirmed_miss is not None and not canceled.is_set():
            confirmed_miss()
        return []

    def recording_releases(self, identity, track, canceled):
        try:
            identity = str(UUID(identity.strip().removeprefix("https://musicbrainz.org/recording/").rstrip("/")))
        except (ValueError, AttributeError):
            raise LookupError("Enter a MusicBrainz recording URL or recording ID.") from None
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
        title = track.title.strip()[:150]
        if not title:
            raise LookupError("Enter a song title.")
        artist = track.artist.strip()[:150]
        primary = re.split(r" · | (?:feat\.?|ft\.?|featuring) ", artist, flags=re.I)[0]
        clean = simplified_title(title)
        params = {"track_name": title}
        if artist:
            params["artist_name"] = artist
        queries = [params, {"q": " ".join(filter(None, (primary, clean)))}]
        if primary:
            queries.append({"track_name": clean})
        for terms in queries:
            if canceled.is_set():
                raise LookupError("Lookup canceled.")
            url = "https://lrclib.net/api/search?" + urlencode(terms)
            data = self.data("LRCLIB", url, canceled, cache=False)
            if not isinstance(data, list):
                raise LookupError("LRCLIB returned an unreadable result.")
            if choices := lyric_choices(data, track):
                return choices
        return []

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
        if item.get("instrumental") is True:
            caption = (caption + " · " if caption else "") + "Instrumental"
        candidate = text_field(item.get("artistName")).casefold()
        artist = track.artist.split(" · ")[0].casefold()
        score = (bool(artist) and candidate != artist, abs(duration * 1000 - track.duration) if duration and track.duration else 86_400_000,
                 album.casefold() != track.album.casefold(), value != synced)
        results.append((score, caption, value))
    return [(caption, value) for _, caption, value in sorted(results, key=lambda item: item[0])[:8]]
