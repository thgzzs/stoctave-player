"""Read-only Audius discovery through the public API."""
from __future__ import annotations

import re
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .library import MusicServer
from .navidrome import SERVER_PAGE, remote_number
from .online import APP_AGENT, LookupError, OnlineClient, text_field

AUDIUS_ID = "audius"
PROFILE = MusicServer(AUDIUS_ID, "Audius", "https://api.audius.co/v1", "")
TRACK_ID = re.compile(r"[A-Za-z0-9]{1,32}")


from . import connectivity


def media_url(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.port not in (None, 443):
        raise LookupError("Audius returned an invalid stream address.")
    return url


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
                            "includePurchaseable": "false"})
        page = self.client.data("Audius", f"{PROFILE.url}/tracks/search?{params}", stopped)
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

    @staticmethod
    def resolve(key, open_url=None):
        if not TRACK_ID.fullmatch(key):
            raise LookupError("Audius does not recognize this track.")
        request = Request(f"{PROFILE.url}/tracks/{key}/stream",
                          headers={"User-Agent": APP_AGENT, "Range": "bytes=0-0"})
        try:
            connectivity.require_network()
            with (open_url or build_opener(MediaRedirect()).open)(request, timeout=7) as response:
                kind = response.headers.get_content_type()
                if not kind.startswith("audio/") and kind != "application/octet-stream":
                    raise LookupError("Audius did not return playable audio for this track.")
                return media_url(response.geturl())
        except HTTPError as error:
            with error:
                if error.code in (401, 403, 404, 410):
                    raise LookupError("This Audius track is unavailable for public playback.") from None
                if error.code in (429, 503):
                    raise LookupError("Audius is busy. Try again later or choose Next.") from None
            raise LookupError("Audius could not open this stream. Retry it or choose Next.") from None
        except OSError:
            raise LookupError("The Audius stream could not be reached. Retry it or choose Next.") from None
