"""Opt-in, account-scoped listening history uploads."""
from __future__ import annotations

import hashlib
import json
import re
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPException
from socket import gaierror
from ssl import SSLCertVerificationError
from time import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from uuid import UUID, uuid4

from .identity import APP_AGENT, APP_NAME
from .navidrome import NoRedirect
from .online import NetworkDisabled, Rejected, retry_delay, text_field

from . import connectivity


API = "https://api.listenbrainz.org/1"
CAPACITY = 500
MAX_FAILURES = 8


class ListenBrainz:
    def __init__(self, opener=None):
        self.open = opener or build_opener(NoRedirect()).open

    def request(self, path, token, canceled, body=None):
        connectivity.require_network()
        if canceled.is_set():
            raise Rejected("ListenBrainz request canceled.")
        if token is not None and not re.fullmatch(r"[A-Za-z0-9_-]{8,160}", token):
            raise Rejected("Enter a valid ListenBrainz user token.", status=401)
        headers = {"User-Agent": APP_AGENT, "Accept": "application/json", "Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Token {token}"
        request = Request(API + path, data=body, headers=headers)
        try:
            connectivity.results["ListenBrainz"] = "Check failed or interrupted"
            with self.open(request, timeout=5) as response:
                payload = response.read(65_537)
        except HTTPError as error:
            with error:
                if error.code in (401, 403):
                    raise Rejected("ListenBrainz rejected the token. Connect again.", status=error.code) from None
                delay = retry_delay(error.headers.get("Retry-After"), "ListenBrainz") if error.code in (429, 503) else 0
                unconfirmed = body is not None and (error.code == 408 or error.code >= 500 and error.code != 503)
                raise Rejected("ListenBrainz could not confirm the request.", status=error.code, delay=delay,
                               unconfirmed=unconfirmed) from None
        except (OSError, HTTPException) as error:
            reason = error.reason if isinstance(error, URLError) else error
            before_send = isinstance(reason, (gaierror, ConnectionRefusedError, SSLCertVerificationError))
            raise Rejected("ListenBrainz could not be reached.", unconfirmed=body is not None and not before_send) from None
        try:
            if len(payload) > 65_536 or not isinstance(data := json.loads(payload), dict):
                raise ValueError
            connectivity.results["ListenBrainz"] = "Reached"
            return data
        except (ValueError, TypeError):
            raise Rejected("ListenBrainz returned an unreadable response.", unconfirmed=body is not None) from None

    def validate(self, token, canceled):
        data = self.request("/validate-token", token, canceled)
        account = text_field(data.get("user_name"), 200)
        if data.get("valid") is not True or not account:
            raise Rejected("ListenBrainz rejected the token.", status=401)
        return account

    def playing_now(self, token, entry, canceled):
        body = json.dumps({"listen_type": "playing_now", "payload": [{"track_metadata": entry["track_metadata"]}]}).encode()
        self.request("/submit-listens", token, canceled, body)

    def submit(self, token, entry, canceled):
        # The only transmitted fields are from this explicitly constructed payload.
        body = json.dumps({"listen_type": "single", "payload": [entry]}).encode()
        if self.request("/submit-listens", token, canceled, body).get("status") != "ok":
            raise Rejected("ListenBrainz did not acknowledge the listen.", unconfirmed=True)


def metadata_text(value):
    value = text_field(value)
    if "://" in value or value.casefold().startswith(("/", "\\", "file:")) or re.match(r"^[A-Za-z]:[\\/]", value):
        return ""
    return value


def submission_metadata(track, recording):
    return listen_payload(track.artist, track.title, track.album, recording)


def listen_payload(artist, title, release, recording):
    artist, title = metadata_text(artist), metadata_text(title)
    if not artist or not title:
        return None
    metadata = {"artist_name": artist, "track_name": title}
    if album := metadata_text(release):
        metadata["release_name"] = album
    extras = {"media_player": APP_NAME, "submission_client": APP_NAME}
    try:
        extras["recording_mbid"] = str(UUID(recording))
    except (TypeError, ValueError, AttributeError):
        pass
    metadata["additional_info"] = extras
    return {"track_metadata": metadata}


@dataclass
class ElapsedListen:
    previous: tuple[int, float] | None = None
    heard: int = 0
    started_at_ms: int = 0
    queued: bool = False
    playback_id: str = field(default_factory=lambda: uuid4().hex)

    def advance(self, position, now, wall_ms, duration, *, server=False):
        before, self.previous = self.previous, (position, now)
        if self.queued or type(duration) is not int or duration < 1000 or server and duration <= 30_000:
            self.previous = None
            return False
        if not before:
            return False
        moved, elapsed = position - before[0], round(1000 * (now - before[1]))
        if 0 < elapsed <= 1500 and 0 < moved <= elapsed + 120:
            self.heard += min(moved, elapsed)
            self.started_at_ms = self.started_at_ms or wall_ms - elapsed
        return self.heard >= min(240_000, (duration + 1) // 2)


def profile_route(profile, *, direct=False):
    """Bind to the exact server, endpoint and user without storing its URL."""
    identity = json.dumps([profile.id, profile.url, profile.username]).encode()
    return ("direct:" if direct else "server:") + hashlib.sha256(identity).hexdigest()


def service(route):
    return route if route.startswith("server:") else "listenbrainz"


def queue_listen(catalog, account, event, track, started_at_ms, *, route="", playback_id=""):
    server = route.startswith("server:")
    if (not account or started_at_ms < 1000 or track.live or type(track.duration) is not int
            or track.duration < 1000 or server and track.duration <= 30_000):
        return False
    with closing(catalog.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT d.recording_id FROM listening_events e
            LEFT JOIN online_details d ON d.track=e.track WHERE e.id=? AND e.track=?
            AND e.playback_id=? AND e.listen_queued=0""", (event, track.id, playback_id)).fetchone()
        if not row:
            return False
        payload = submission_metadata(track, row[0])
        if server:
            if not track.server_id or not metadata_text(track.remote_id):
                return False
            payload = {"id": track.remote_id, "track_metadata": (payload or {}).get("track_metadata", {})}
        elif not payload:
            return False
        inserted = db.execute("""INSERT OR IGNORE INTO listenbrainz_pending(event,account,payload,started_at_ms,route)
                   VALUES(?,?,?,?,?)""", (event, account, json.dumps(payload), started_at_ms, route)).rowcount
        if not inserted:
            return False
        db.execute("UPDATE listening_events SET listen_queued=1 WHERE id=?", (event,))
        if db.execute("SELECT count(*) FROM listenbrainz_pending").fetchone()[0] > CAPACITY:
            # Never evict an in-flight or uncertain submission. Prefer evicting
            # an older ordinary listen for this account before another user.
            victim, = db.execute("""SELECT event FROM listenbrainz_pending
                WHERE delivery_unconfirmed=0 AND claim=''
                ORDER BY event=? ASC, (account=? AND route=?) DESC, event LIMIT 1""", (event, account, route)).fetchone()
            db.execute("DELETE FROM listenbrainz_pending WHERE event=?", (victim,))
            db.execute("""INSERT INTO settings(key,value) VALUES('discarded_listens','1')
                ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1""")
        return True


def cooling(catalog, account, route, now):
    return bool(catalog.query("SELECT 1 FROM listen_cooldowns WHERE service=? AND account=? AND until>?",
                              (service(route), account, now)))


def backoff(catalog, account, route, until, now):
    with closing(catalog.connect()) as db, db:
        db.execute("DELETE FROM listen_cooldowns WHERE until<=?", (now,))
        db.execute("""INSERT INTO listen_cooldowns VALUES(?,?,?)
                      ON CONFLICT(service,account) DO UPDATE SET until=max(until,excluded.until)""",
                   (service(route), account, until))


def wire_entry(payload, started_at_ms, server):
    try:
        entry = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(entry, dict) or type(started_at_ms) is not int:
        return None
    if server:
        key = entry.get("id")
        if not 1000 <= started_at_ms <= 253402300799999 or not isinstance(key, str) or not metadata_text(key):
            return None
        return key
    seconds = started_at_ms // 1000 or entry.get("listened_at", 0)
    if type(seconds) is not int or not 0 < seconds <= 253402300799:
        return None
    # Rebuild even legacy entries through the allowlist before a retry.
    metadata = entry.get("track_metadata")
    if not isinstance(metadata, dict):
        return None
    extra = metadata.get("additional_info")
    recording = extra.get("recording_mbid") if isinstance(extra, dict) else None
    entry = listen_payload(metadata.get("artist_name"), metadata.get("track_name"),
                           metadata.get("release_name"), recording)
    return entry and entry | {"listened_at": seconds}


def deliver(catalog, account, token, client, canceled, *, route="", clock=lambda: int(time())):
    server = route.startswith("server:")
    if server and (account != client.profile.username or profile_route(client.profile) != route):
        return ""
    # Claim and persist uncertainty before releasing SQLite for network I/O.
    # A late response may resolve only its own claim, even after manual retry.
    claim = uuid4().hex
    now = clock()
    if canceled.is_set() or connectivity.offline.is_set():
        return ""
    with closing(catalog.connect()) as db, db:
        row = db.execute("""UPDATE listenbrainz_pending SET delivery_unconfirmed=1, claim=?
            WHERE event=(SELECT event FROM listenbrainz_pending
                WHERE account=? AND route=? AND delivery_unconfirmed=0 AND attempts<? AND next_attempt<=?
                AND NOT EXISTS(SELECT 1 FROM listen_cooldowns WHERE service=? AND account=? AND until>?)
                ORDER BY event LIMIT 1)
            RETURNING event,payload,attempts,started_at_ms""",
            (claim, account, route, MAX_FAILURES, now, service(route), account, now)).fetchone()
    if not row:
        return ""
    event, payload, attempts, started_at_ms = row
    identity = event, claim
    try:
        entry = wire_entry(payload, started_at_ms, server)
        if not entry:
            raise Rejected("Invalid saved listen.", status=400)
        if canceled.is_set() or connectivity.offline.is_set():
            raise NetworkDisabled()
        if server:
            client.scrobble(entry, started_at_ms, canceled)
        else:
            client.submit(token, entry, canceled)
    except NetworkDisabled:
        catalog.write("UPDATE listenbrainz_pending SET delivery_unconfirmed=0,claim='' WHERE event=? AND claim=?",
                      identity)
        return ""
    except Rejected as error:
        if error.unconfirmed:
            return "unconfirmed"
        failure, next_attempt = "retry", 0
        if error.status == 401 or not server and error.status == 403:
            failure = "credentials"
        elif server and error.status in (403, 404, 405, 501):
            failure = "permission" if error.status == 403 else "unsupported"
        else:
            attempts += 1
            if 300 <= error.status < 500 and error.status not in (408, 425, 429):
                attempts = MAX_FAILURES
            delay = max(error.delay, min(3600, 15 * (2 ** attempts)))
            next_attempt = clock() + delay
            if error.status in (429, 503):
                backoff(catalog, account, route, next_attempt, clock())
        catalog.write("""UPDATE listenbrainz_pending SET delivery_unconfirmed=0,claim='',attempts=?,next_attempt=?
                          WHERE event=? AND claim=?""", (attempts, next_attempt, *identity))
        return failure
    catalog.write("DELETE FROM listenbrainz_pending WHERE event=? AND claim=?", identity)
    return "sent"
