"""Read-only Audius discovery through the public API."""
from __future__ import annotations

import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import connectivity
from .library import MusicServer
from .navidrome import SERVER_PAGE, remote_number
from .online import APP_AGENT, LookupError, OnlineClient, text_field

AUDIUS_ID = "audius"
PROFILE = MusicServer(AUDIUS_ID, "Audius", "https://api.audius.co/v1", "")
TRACK_ID = re.compile(r"[A-Za-z0-9]{1,32}")


def media_url(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.hostname and parts.username is None
                and parts.port in (None, 443) and not re.search(r"[\x00-\x20\x7f]", url)):
            return url
    except ValueError:
        pass
    raise LookupError("Audius returned an invalid stream address.")


class MediaRedirect(HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        connectivity.require_network()
        return super().redirect_request(req, fp, code, msg, headers, media_url(newurl))


class Audius:
    profile = PROFILE

    def __init__(self, client=None):
        self.client = client or OnlineClient()

    def browse(self, stopped, _section, offset=0, *, key="", query=""):
        if not query.strip():
            return []
        params = urlencode({"query": query[:250], "offset": offset, "limit": SERVER_PAGE + 1,
                            "includePurchaseable": "false", "app_name": "Stoctave"})
        # A full search page includes nested user profiles and descriptions.
        page = self.client.data("Audius", f"{PROFILE.url}/tracks/search?{params}", stopped, limit=4_194_304)
        if not isinstance(page, dict) or not isinstance(items := page.get("data"), list):
            raise LookupError("Audius returned an unexpected search response. Try again.")
        # Keep non-playable results in the page count so pagination still reaches later matches.
        return [self.track(item) for item in items[:SERVER_PAGE + 1]]

    @staticmethod
    def track(value):
        if not isinstance(value, dict):
            return None
        key = value.get("id")
        if (not isinstance(key, str) or not TRACK_ID.fullmatch(key) or value.get("is_streamable") is False
                or value.get("is_stream_gated") or value.get("is_unlisted") or value.get("is_available") is False
                or value.get("stream_conditions")):
            return None
        user = value.get("user")
        return {
            "id": key, "title": text_field(value.get("title")),
            "artist": text_field(user.get("name")) if isinstance(user, dict) else "",
            "genre": text_field(value.get("genre")), "duration": remote_number(value, "duration", 86_400),
        }

    def track_page(self, key, stopped):
        if not TRACK_ID.fullmatch(key):
            raise LookupError("Audius does not recognize this track.")
        result = self.client.data("Audius", f"{PROFILE.url}/tracks/{key}?app_name=Stoctave", stopped)
        row = result.get("data") if isinstance(result, dict) else None
        path = row.get("permalink") if isinstance(row, dict) else None
        if not isinstance(path, str) or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[^/?#\\\s]+", path):
            raise LookupError("This track page is unavailable.")
        return "https://audius.co" + path

    @staticmethod
    def resolve(key, open_url=None):
        if not isinstance(key, str) or not TRACK_ID.fullmatch(key):
            raise LookupError("Audius does not recognize this track.")
        url = f"{PROFILE.url}/tracks/{key}/stream?app_name=Stoctave"
        open_stream = open_url or build_opener(MediaRedirect()).open
        for ranged in (True, False):
            request = Request(url, headers={"User-Agent": APP_AGENT})
            if ranged:
                request.add_header("Range", "bytes=0-0")
            try:
                connectivity.require_network()
                with open_stream(request, timeout=7) as response:
                    kind = response.headers.get_content_type()
                    if not kind.startswith("audio/") and kind != "application/octet-stream":
                        raise LookupError("Audius did not return playable audio for this track.")
                    return media_url(response.geturl())
            except HTTPError as error:
                with error:
                    # Some media hosts reject a one-byte probe. Close the
                    # ordinary GET as soon as its headers arrive.
                    if ranged and error.code in (400, 416):
                        continue
                    if error.code in (401, 403, 404, 410):
                        raise LookupError("This Audius track is unavailable for public playback.") from None
                    if error.code in (429, 503):
                        raise LookupError("Audius is busy. Try again later or choose Next.") from None
                raise LookupError("Audius could not open this stream. Retry it or choose Next.") from None
            except OSError:
                raise LookupError("The Audius stream could not be reached. Retry it or choose Next.") from None
