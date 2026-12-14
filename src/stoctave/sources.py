"""Source decisions are lazy. Temporary URLs never enter the queue or catalog."""
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

from .connectivity import require_network


def kind(track):
    if not track:
        return "missing"
    if track.live:
        return "radio"
    if track.server_id in ("audius", "jamendo"):
        return track.server_id
    if track.server_id:
        return "server"
    return "cue" if track.cue_path else "local"


def available(track):
    try:
        return bool(track and not track.missing and (track.streamed or Path(track.path).is_file()))
    except OSError:
        return False


def preload(current, following):
    return following if kind(current) == kind(following) == "local" else None


def server_stream(client, track, kbps):
    require_network()
    client.probe(Event())
    return client.stream(track.remote_id, kbps)


def station_addresses(track, alternate):
    return list(dict.fromkeys(url for url in (track.path, alternate) if url.startswith(("https://", "http://"))))


def station_choices(client, directory_id, url, inspect, tried):
    from .radio import station_url, stream_candidates
    require_network()
    if client:
        url = station_url(client.station_stream(directory_id, Event()))
    return [address for address in stream_candidates(url, inspect=inspect) if address not in tried]


def needs_inspection(url, probe):
    from .radio import PLAYLIST_SUFFIXES
    return probe or urlsplit(url).path.casefold().endswith(PLAYLIST_SUFFIXES)


def resolve(resolver):
    try:
        require_network()
        return resolver(), ""
    except OSError:
        return "", "Source unreachable. Check your connection or choose Next."
    except ValueError as error:
        return "", str(error)


class RadioTimer:
    """Count only active listening time, dropping reconnect and sleep intervals."""
    def __init__(self, minutes=0):
        self.remaining = minutes * 60
        self.last = None

    def expired(self, now, ready):
        before = self.last
        self.last = now if ready else None
        if not self.remaining or before is None or not ready:
            return False
        if 0 < now - before < 2:
            self.remaining = max(0, self.remaining - (now - before))
        return not self.remaining
