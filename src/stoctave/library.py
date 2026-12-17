"""SQLite catalog, local metadata and incremental discovery."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat as stat_mode
import time
import unicodedata
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass, fields
from difflib import SequenceMatcher, get_close_matches
from itertools import islice
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

import mutagen

from .cue import read_cue
from .tags import fingerprint

AUDIO = frozenset(".flac .wav .wave .alac .aiff .aif .aifc .ape .wv .mp3 .mp2 .m4a .m4b .mp4 .aac .ogg .oga .opus .wma .mka .mpc .dsf".split())
PAGE = 200
ART_LIMIT = 8 * 1024 * 1024
AVAILABLE, MISSING, OFFLINE = 0, 1, 2


@dataclass(frozen=True, slots=True)
class Track:
    id: int
    path: str
    title: str
    artist: str
    album: str
    album_artist: str
    genre: str
    year: str
    disc: int
    number: int
    duration: int
    codec: str
    rate: int
    depth: int
    channels: int
    bitrate: int
    artwork: str
    favorite: int
    plays: int
    last_played: int
    added: int
    missing: int
    rating: int = 0
    cue_path: str = ""
    segment_start: int = 0
    segment_end: int = 0
    server_id: str = ""
    remote_id: str = ""
    remote_album: str = ""
    remote_cover: str = ""
    server_name: str = ""

    @property
    def credit(self):
        return self.artist or "Unknown artist"

    @property
    def live(self):
        return self.id < 0

    @property
    def streamed(self):
        return self.live or bool(self.server_id)

    @property
    def record(self):
        return self.album or "Unknown album"


@dataclass(frozen=True, slots=True)
class MusicServer:
    id: str
    name: str
    url: str
    username: str


@dataclass(frozen=True, slots=True)
class RelinkPreview:
    track: Track
    target: Path
    snapshot: tuple
    title: str
    artist: str
    duration: int
    matched_hash: bool


@dataclass(frozen=True, slots=True)
class FolderRelinkMatch:
    key: int
    original: str
    size: int
    mtime: int
    digest: str
    target: str
    identity: str
    target_mtime: int
    source: str
    cue: str


@dataclass(frozen=True, slots=True)
class FolderRelinkPreview:
    original: str
    replacement: Path
    original_range: tuple[str, str]
    matches: tuple[FolderRelinkMatch, ...]
    checks: tuple[tuple[Path, tuple[int, ...]], ...]
    missing: int
    review: int


def clock(milliseconds):
    seconds = max(0, int(milliseconds)) // 1000
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02}:{seconds:02}"
    return f"{minutes}:{seconds:02}"


def path_status(path):
    try:
        return AVAILABLE if stat_mode.S_ISREG(path.stat().st_mode) else MISSING
    except FileNotFoundError:
        try:
            return MISSING if stat_mode.S_ISDIR(path.parent.stat().st_mode) else OFFLINE
        except OSError:
            return OFFLINE
    except OSError:
        return OFFLINE


def file_key(info):
    return f"{info.st_dev:x}:{info.st_ino:x}" if info.st_ino else ""


def file_digest(path, info, stopped):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        while not stopped() and (chunk := stream.read(1_048_576)):
            checksum.update(chunk)
        after = os.fstat(stream.fileno())
    if not stopped() and (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
            info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
        return checksum.hexdigest()
    return None


def path_range(path, separator=os.sep):
    prefix = str(path).rstrip(separator) + separator
    return prefix, prefix[:-1] + chr(ord(separator) + 1)


def track_values(file, discover, artwork_dir):
    info = discover.discover_uri(file.as_uri())
    streams = info.get_audio_streams()
    if not streams:
        raise ValueError("No supported audio stream")
    stream = streams[0]
    caps = stream.get_caps()
    media_type = caps.get_structure(0)
    codec = media_type.get_name().removeprefix("audio/x-").removeprefix("audio/").upper()
    display_codec = "PCM" if codec == "RAW" else codec
    if codec == "MPEG":
        version = media_type.get_value("mpegversion")
        layer = media_type.get_value("layer")
        display_codec = "AAC" if version in (2, 4) else f"MP{layer}" if layer in (1, 2, 3) else "MPEG audio"
    tags = stream.get_tags()

    def tag(name, fallback=""):
        if tags:
            found, value = tags.get_string(name)
            if found:
                return value.strip()
        return fallback

    def number(value, fallback=0):
        match = re.search(r"\d+", value)
        return int(match[0]) if match else fallback

    metadata = {}
    artwork = ""
    header_seconds = 0.0
    try:
        easy = mutagen.File(file, easy=True)
        if easy is not None:
            metadata = dict(easy.tags or {})
            header_seconds = getattr(easy.info, "length", 0) or 0
        art = embedded_art(file)
        if not art:
            for name in ("cover.jpg", "cover.png", "folder.jpg", "Folder.jpg", "front.jpg"):
                image = file.with_name(name)
                if image.is_file() and image.stat().st_size <= ART_LIMIT:
                    art = image.read_bytes()
                    break
        if art and len(art) <= ART_LIMIT:
            key = hashlib.sha256(art).hexdigest()
            target = artwork_dir / key
            if not target.exists():
                target.write_bytes(art)
            artwork = key
    except (OSError, ValueError, mutagen.MutagenError):
        pass

    def first(key, fallback=""):
        values = metadata.get(key, [])
        return str(values[0]).strip() if values else tag(key, fallback)

    def joined(key):
        return " · ".join(dict.fromkeys(metadata.get(key, []))) or tag(key)

    duration = info.get_duration()
    if not 0 < duration < 2**63 and 0 < header_seconds < 2**63 / 1_000_000_000:
        duration = round(header_seconds * 1_000_000_000)
    return dict(
        title=first("title", file.stem), artist=joined("artist"), album=first("album"),
        album_artist=first("albumartist", tag("album-artist")), genre=joined("genre"),
        year=first("date")[:4],
        release_type=next((str(metadata[key][0]).lower().strip() for key in
                           ("releasetype", "musicbrainz_albumtype", "musicbrainz album type")
                           if metadata.get(key)), ""),
        disc=number(first("discnumber"), tags.get_uint("album-disc-number")[1] if tags else 0),
        number=number(first("tracknumber"), tags.get_uint("track-number")[1] if tags else 0),
        duration=duration // 1_000_000 if 0 < duration < 2**63 else 0,
        codec=display_codec,
        rate=stream.get_sample_rate(),
        depth=stream.get_depth() if codec in ("FLAC", "ALAC", "RAW", "WAVPACK", "APE", "AIFF") else 0,
        channels=stream.get_channels(), bitrate=stream.get_bitrate(), artwork=artwork,
    )


def embedded_art(file):
    media = mutagen.File(file)
    if media is None:
        return None
    pictures = getattr(media, "pictures", ())
    if pictures:
        return next((p.data for p in pictures if p.type == 3), pictures[0].data)
    tags = media.tags
    if tags is None:
        return None
    if hasattr(tags, "getall"):
        images = tags.getall("APIC")
        if images:
            return next((p.data for p in images if p.type == 3), images[0].data)
    if tags.get("covr"):
        return bytes(tags["covr"][0])
    for key in ("metadata_block_picture", "METADATA_BLOCK_PICTURE"):
        if tags.get(key):
            import base64
            from mutagen.flac import Picture
            picture = tags[key][0]
            if isinstance(picture, str) and len(picture) < ART_LIMIT * 2:
                return Picture(base64.b64decode(picture)).data
    return None


TRACK_COLUMN_ALIASES = {
    "server_name": "CASE WHEN t.server_id='jamendo' THEN 'Jamendo' WHEN t.server_id<>'' THEN "
                   "coalesce((SELECT name FROM music_servers WHERE id=t.server_id),"
                   "(SELECT name FROM portable_servers WHERE id=t.server_id),'') ELSE '' END",
    "artwork": "COALESCE(NULLIF(t.custom_artwork, ''), t.artwork)",
    "path": "COALESCE(NULLIF(t.source_path, ''), t.path)",
}
TRACK_COLUMNS = ", ".join(TRACK_COLUMN_ALIASES.get(field.name, "t." + field.name) for field in fields(Track))
PLAYLIST_ENTRIES = """CREATE TABLE IF NOT EXISTS playlist_tracks (
    id INTEGER PRIMARY KEY, playlist INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    track INTEGER REFERENCES tracks(id), position INTEGER NOT NULL,
    station INTEGER REFERENCES radio_stations(id), CHECK((track IS NULL) <> (station IS NULL))
)"""
PLAYLIST_INSERT = "INSERT INTO playlist_tracks(playlist,track,station,position) VALUES(?,?,?,?)"
PLAYLIST_JOIN = """playlist_tracks p LEFT JOIN tracks t ON t.id=p.track
    LEFT JOIN radio_stations r ON r.id=p.station"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, mtime INTEGER NOT NULL, size INTEGER NOT NULL,
    title TEXT NOT NULL, artist TEXT NOT NULL, album TEXT NOT NULL, album_artist TEXT NOT NULL,
    genre TEXT NOT NULL, year TEXT NOT NULL, disc INTEGER NOT NULL, number INTEGER NOT NULL,
    duration INTEGER NOT NULL, codec TEXT NOT NULL, rate INTEGER NOT NULL, depth INTEGER NOT NULL,
    channels INTEGER NOT NULL, bitrate INTEGER NOT NULL, artwork TEXT NOT NULL,
    favorite INTEGER NOT NULL DEFAULT 0, plays INTEGER NOT NULL DEFAULT 0,
    last_played INTEGER NOT NULL DEFAULT 0, added INTEGER NOT NULL, missing INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS album_order ON tracks(album, album_artist, disc, number);
CREATE INDEX IF NOT EXISTS by_added ON tracks(added DESC, id DESC);
CREATE INDEX IF NOT EXISTS by_played ON tracks(last_played DESC);
CREATE INDEX IF NOT EXISTS visible_title ON tracks(title COLLATE NOCASE,id) WHERE missing=0;
CREATE TABLE IF NOT EXISTS playlists (id INTEGER PRIMARY KEY, name TEXT NOT NULL, rules TEXT);
""" + PLAYLIST_ENTRIES + """;
CREATE INDEX IF NOT EXISTS playlist_order ON playlist_tracks(playlist, position);
CREATE TABLE IF NOT EXISTS playlist_undo (
    playlist INTEGER PRIMARY KEY REFERENCES playlists(id) ON DELETE CASCADE,
    original TEXT NOT NULL, committed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS roots(path TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS online_details (
    track INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    release_id TEXT NOT NULL DEFAULT '',
    lyrics TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS musicbrainz_misses (query TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS music_servers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, username TEXT NOT NULL,
    UNIQUE(url, username)
);
CREATE TABLE IF NOT EXISTS portable_servers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    profile TEXT REFERENCES music_servers(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS server_covers (
    server_id TEXT NOT NULL REFERENCES music_servers(id), cover_id TEXT NOT NULL,
    artwork TEXT NOT NULL, used_at INTEGER NOT NULL, PRIMARY KEY(server_id,cover_id)
);
CREATE TABLE IF NOT EXISTS radio_stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    saved INTEGER NOT NULL DEFAULT 0, favorite INTEGER NOT NULL DEFAULT 0,
    directory_id TEXT NOT NULL DEFAULT '', alternate TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS radio_bookmarks (
    id INTEGER PRIMARY KEY, station INTEGER NOT NULL REFERENCES radio_stations(id),
    title TEXT NOT NULL, artist TEXT NOT NULL, heard_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS listening_events(
    id INTEGER PRIMARY KEY, track INTEGER NOT NULL REFERENCES tracks(id) ON DELETE CASCADE,
    played_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS listening_recent ON listening_events(played_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS listening_by_track ON listening_events(track, played_at DESC);
CREATE TABLE IF NOT EXISTS listenbrainz_pending(
    event INTEGER PRIMARY KEY REFERENCES listening_events(id) ON DELETE CASCADE,
    account TEXT NOT NULL, payload TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, next_attempt INTEGER NOT NULL DEFAULT 0,
    started_at_ms INTEGER NOT NULL DEFAULT 0,
    delivery_unconfirmed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS listen_cooldowns(
    service TEXT NOT NULL, account TEXT NOT NULL, until INTEGER NOT NULL,
    PRIMARY KEY(service,account)
);
CREATE TABLE IF NOT EXISTS external_bookmarks(
    id INTEGER PRIMARY KEY, provider TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS replaygain (
    track INTEGER PRIMARY KEY REFERENCES tracks(id) ON DELETE CASCADE,
    mtime INTEGER NOT NULL, size INTEGER NOT NULL,
    track_gain REAL NOT NULL, track_peak REAL NOT NULL, album_gain REAL, album_peak REAL,
    album_key TEXT NOT NULL DEFAULT ''
);
"""
SEARCH_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS track_search USING fts5(
    title, artist, album, album_artist, genre, path, content='tracks', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS search_insert AFTER INSERT ON tracks BEGIN
    INSERT INTO track_search(rowid,title,artist,album,album_artist,genre,path)
    VALUES (new.id,new.title,new.artist,new.album,new.album_artist,new.genre,new.path);
END;
CREATE TRIGGER IF NOT EXISTS search_update AFTER UPDATE OF title,artist,album,album_artist,genre,path ON tracks BEGIN
    INSERT INTO track_search(track_search,rowid,title,artist,album,album_artist,genre,path)
    VALUES ('delete',old.id,old.title,old.artist,old.album,old.album_artist,old.genre,old.path);
    INSERT INTO track_search(rowid,title,artist,album,album_artist,genre,path)
    VALUES (new.id,new.title,new.artist,new.album,new.album_artist,new.genre,new.path);
END;
"""
SORT = {
    "title": "t.title COLLATE NOCASE, t.id",
    "artist": "t.artist COLLATE NOCASE, t.album COLLATE NOCASE, t.disc, t.number, t.id",
    "album": "t.album COLLATE NOCASE, t.disc, t.number, t.title COLLATE NOCASE, t.id",
    "added": "t.added DESC, t.id DESC",
    "played": "t.last_played DESC, t.id",
    "popular": "t.plays DESC, t.last_played DESC, t.id",
    "duration": "t.duration, t.id",
    "rating": "t.rating DESC, t.title COLLATE NOCASE, t.id",
}
RULES = {"artist", "album", "genre", "year", "codec", "rate", "plays", "favorite", "duration", "added", "last_played", "bitrate", "rating"}


class Catalog:
    def __init__(self, data_dir):
        self.directory = Path(data_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.artwork = self.directory / "artwork"
        self.artwork.mkdir(exist_ok=True)
        self.database = self.directory / "library.sqlite3"
        self.initialize()

    def initialize(self):
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
                for table, columns in {
                    "tracks": {"release_type": "TEXT NOT NULL DEFAULT ''",
                               "rating": "INTEGER NOT NULL DEFAULT 0 CHECK(rating BETWEEN 0 AND 5)",
                               "custom_artwork": "TEXT NOT NULL DEFAULT ''", "content_hash": "TEXT NOT NULL DEFAULT ''",
                               "file_key": "TEXT NOT NULL DEFAULT ''",
                               "source_path": "TEXT NOT NULL DEFAULT ''", "cue_path": "TEXT NOT NULL DEFAULT ''",
                               "segment_start": "INTEGER NOT NULL DEFAULT 0", "segment_end": "INTEGER NOT NULL DEFAULT 0",
                               "server_id": "TEXT NOT NULL DEFAULT ''", "remote_id": "TEXT NOT NULL DEFAULT ''",
                               "remote_album": "TEXT NOT NULL DEFAULT ''", "remote_cover": "TEXT NOT NULL DEFAULT ''"},
                    "playlists": {"folder": "TEXT NOT NULL DEFAULT ''", "cover": "TEXT NOT NULL DEFAULT ''"},
                    "playlist_undo": {"undone": "INTEGER NOT NULL DEFAULT 0"},
                    "listening_events": {"playback_id": "TEXT NOT NULL DEFAULT ''",
                                         "listen_queued": "INTEGER NOT NULL DEFAULT 0"},
                    "listenbrainz_pending": {"delivery_unconfirmed": "INTEGER NOT NULL DEFAULT 0",
                                             "route": "TEXT NOT NULL DEFAULT ''", "claim": "TEXT NOT NULL DEFAULT ''"},
                    "online_details": {"stream_metadata": "TEXT NOT NULL DEFAULT '{}'", "recording_id": "TEXT NOT NULL DEFAULT ''", "attached_lyrics": "TEXT NOT NULL DEFAULT ''",
                                       "lyrics_provider": "TEXT NOT NULL DEFAULT ''", "lyrics_choice": "TEXT NOT NULL DEFAULT ''",
                                       "lyrics_shift": "INTEGER NOT NULL DEFAULT 0"},
                    "radio_stations": {"station_order": "INTEGER", "directory_id": "TEXT NOT NULL DEFAULT ''", "alternate": "TEXT NOT NULL DEFAULT ''",
                                       "rating": "INTEGER NOT NULL DEFAULT 0 CHECK(rating BETWEEN 0 AND 5)"},
                }.items():
                    available = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                    for column, declaration in columns.items():
                        if column not in available:
                            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
                if not any(row[1] == "station" for row in db.execute("PRAGMA table_info(playlist_tracks)")):
                    db.execute("ALTER TABLE playlist_tracks RENAME TO previous_playlist_tracks")
                    db.execute(PLAYLIST_ENTRIES)
                    db.execute("""INSERT INTO playlist_tracks(id,playlist,track,position)
                        SELECT id,playlist,track,position FROM previous_playlist_tracks""")
                    db.execute("DROP TABLE previous_playlist_tracks")
                    db.execute("CREATE INDEX playlist_order ON playlist_tracks(playlist,position)")
                if db.execute("PRAGMA user_version").fetchone()[0] < 1:
                    if not any(row[1] == "started_at_ms" for row in db.execute("PRAGMA table_info(listenbrainz_pending)")):
                        db.execute("ALTER TABLE listenbrainz_pending ADD COLUMN started_at_ms INTEGER NOT NULL DEFAULT 0")
                    # Older rows stored Unix seconds in their frozen submission payload.
                    db.execute("""UPDATE listenbrainz_pending SET started_at_ms = 1000 * json_extract(payload,'$.listened_at')
                        WHERE started_at_ms=0 AND CASE WHEN json_valid(payload) THEN
                        json_type(payload,'$.listened_at')='integer' AND json_extract(payload,'$.listened_at') BETWEEN 1 AND 253402300799
                        ELSE 0 END""")
                    db.execute("PRAGMA user_version=1")
                db.execute("CREATE INDEX IF NOT EXISTS station_positions ON radio_stations(favorite,station_order) WHERE saved=1")
                db.execute("CREATE INDEX IF NOT EXISTS by_size ON tracks(size) WHERE missing=0")
                db.execute("CREATE INDEX IF NOT EXISTS by_hash ON tracks(content_hash) WHERE content_hash<>'' AND missing=0")
                db.execute("CREATE INDEX IF NOT EXISTS by_file_key ON tracks(file_key) WHERE file_key<>''")
                db.execute("CREATE INDEX IF NOT EXISTS by_known_hash_size ON tracks(size) WHERE content_hash<>''")
                db.execute("CREATE INDEX IF NOT EXISTS track_server_cover ON tracks(server_id,remote_cover) WHERE server_id<>''")
                db.execute("CREATE INDEX IF NOT EXISTS by_recording ON online_details(recording_id) WHERE recording_id<>''")
                db.execute("CREATE INDEX IF NOT EXISTS by_cue ON tracks(cue_path,number) WHERE cue_path<>''")
            try:
                db.execute("BEGIN IMMEDIATE")
                before = db.execute("SELECT 1 FROM sqlite_master WHERE name='track_search'").fetchone()
                # executescript would commit any active transaction before executing its SQL.
                statement = ""
                for line in SEARCH_SCHEMA.splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        db.execute(statement)
                        statement = ""
                if before is None:
                    db.execute("INSERT INTO track_search(track_search) VALUES ('rebuild')")
                db.commit()
                self.fts = True
            except sqlite3.OperationalError as exc:
                db.rollback()
                if "no such module" not in str(exc) and "no such tokenizer" not in str(exc):
                    raise
                self.fts = False

    def connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def query(self, sql, params=()):
        with closing(self.connect()) as db:
            return db.execute(sql, params).fetchall()

    def write(self, sql, params=()):
        with closing(self.connect()) as db, db:
            return db.execute(sql, params).lastrowid

    def track(self, key):
        if isinstance(key, int) and key < 0:
            rows = self.query("SELECT id,url,name,favorite,rating FROM radio_stations WHERE id=?", (-key,))
            return self.station_track(*rows[0]) if rows else None
        row = self.query(f"SELECT {TRACK_COLUMNS} FROM tracks t WHERE t.id=?", (key,))
        return Track(*row[0]) if row else None

    def music_servers(self):
        return [MusicServer(*row) for row in self.query(
            "SELECT id,name,url,username FROM music_servers WHERE id<>'audius' ORDER BY name COLLATE NOCASE,id")]

    def save_music_server(self, profile):
        with closing(self.connect()) as db, db:
            db.execute("""INSERT INTO music_servers(id,name,url,username) VALUES(?,?,?,?)
                ON CONFLICT(url,username) DO UPDATE SET name=excluded.name""",
                (profile.id, profile.name, profile.url, profile.username))
            row = db.execute("SELECT id,name,url,username FROM music_servers WHERE url=? AND username=?",
                             (profile.url, profile.username)).fetchone()
            return MusicServer(*row)

    def portable_server(self, key):
        return next(iter(self.query("SELECT name,profile FROM portable_servers WHERE id=?", (key,))), None)

    def resolve_music_server(self, key):
        rows = self.query("""SELECT id,name,url,username FROM music_servers
            WHERE id<>'audius' AND id=coalesce((SELECT profile FROM portable_servers WHERE id=?),?)""", (key, key))
        return MusicServer(*rows[0]) if rows else None

    def server_tracks(self, profile, items, album=None):
        """Upsert displayed tracks without replacing their playlist or queue identities."""
        from .navidrome import remote_number, remote_text

        album = album or {}
        now = int(time.time())
        keys = []
        with closing(self.connect()) as db, db:
            for item in items:
                remote_id = remote_text(item, "id")
                path = f"sonora-server:{profile.id}/{quote(remote_id, safe='')}"
                cover = remote_text(item, "coverArt", remote_text(album, "coverArt"))
                cached = db.execute("SELECT artwork FROM server_covers WHERE server_id=? AND cover_id=?",
                                    (profile.id, cover)).fetchone() if cover else None
                data = (path, remote_text(item, "title") or remote_id, remote_text(item, "artist"),
                        remote_text(item, "album", remote_text(album, "name")), remote_text(album, "artist"),
                        remote_text(item, "genre"), str(remote_number(item, "year", 9999) or ""),
                        remote_number(item, "discNumber", 9999), remote_number(item, "track", 9999),
                        remote_number(item, "duration", 2_147_483) * 1000,
                        remote_text(item, "suffix", size=10).upper(), now, profile.id, remote_id,
                        remote_text(item, "albumId", remote_text(album, "id")), cover, cached[0] if cached else "")
                row = db.execute("""INSERT INTO tracks
                    (path,title,artist,album,album_artist,genre,year,disc,number,duration,codec,added,server_id,
                    remote_id,remote_album,remote_cover,artwork,mtime,size,rate,depth,channels,bitrate)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,0,0,0,0)
                    ON CONFLICT(path) DO UPDATE SET
                    title=excluded.title,artist=excluded.artist,album=excluded.album,
                    album_artist=COALESCE(NULLIF(excluded.album_artist,''),tracks.album_artist), genre=excluded.genre,
                    year=excluded.year,disc=excluded.disc,number=excluded.number,duration=excluded.duration,
                    codec=excluded.codec,remote_album=COALESCE(NULLIF(excluded.remote_album,''),tracks.remote_album),
                    artwork=CASE WHEN excluded.artwork<>'' THEN excluded.artwork
                        WHEN excluded.remote_cover<>tracks.remote_cover AND excluded.remote_cover<>'' THEN ''
                        ELSE tracks.artwork END,
                    remote_cover=COALESCE(NULLIF(excluded.remote_cover,''),tracks.remote_cover),missing=0
                    RETURNING id""", data).fetchone()
                keys.append(row[0])
        tracks = self.track_map(keys)
        return [tracks[key] for key in keys]

    def set_server_cover(self, server_id, cover_id, artwork=""):
        with closing(self.connect()) as db, db:
            now = time.time_ns()
            if artwork:
                db.execute("""INSERT INTO server_covers VALUES(?,?,?,?)
                    ON CONFLICT(server_id,cover_id) DO UPDATE SET artwork=excluded.artwork,used_at=excluded.used_at""",
                    (server_id, cover_id, artwork, now))
            else:
                row = db.execute("""UPDATE server_covers SET used_at=? WHERE server_id=? AND cover_id=?
                    RETURNING artwork""", (now, server_id, cover_id)).fetchone()
                if row is None:
                    return False
                artwork = row[0]
            db.execute("UPDATE tracks SET artwork=? WHERE server_id=? AND remote_cover=?",
                       (artwork, server_id, cover_id))
            evicted = db.execute("""DELETE FROM server_covers WHERE (server_id,cover_id) IN (
                SELECT server_id,cover_id FROM server_covers ORDER BY used_at DESC LIMIT -1 OFFSET 128)
                RETURNING server_id,cover_id""").fetchall()
            db.executemany("UPDATE tracks SET artwork='' WHERE server_id=? AND remote_cover=?", evicted)
            return True

    @staticmethod
    def station_track(key, url, name, favorite, rating=0):
        return Track(-key, url, name, "", "", "", "", "", 0, 0, 0, "", 0, 0, 0, 0, "",
                     favorite, 0, 0, 0, AVAILABLE, rating=rating)

    def station(self, url, name, *, saved=False, directory_id="", alternate=""):
        with closing(self.connect()) as db, db:
            existing = db.execute("SELECT id FROM radio_stations WHERE directory_id=? AND directory_id<>'' LIMIT 1",
                                  (directory_id,)).fetchone() if directory_id else None
            if existing:
                key = existing[0]
                # Preserve existing queue IDs and bookmarks when the broadcaster changes address.
                taken = db.execute("SELECT id FROM radio_stations WHERE url=? AND id<>?", (url, key)).fetchone()
                if taken:
                    db.execute("UPDATE radio_stations SET alternate=? WHERE id=?", (url, key))
                else:
                    db.execute("UPDATE radio_stations SET url=?,alternate=? WHERE id=?", (url, alternate, key))
                return -key
            db.execute("""INSERT INTO radio_stations(url,name,saved,directory_id,alternate) VALUES(?,?,?,?,?)
                ON CONFLICT(url) DO UPDATE SET saved=max(saved,excluded.saved),
                    name=case when excluded.saved then excluded.name else name end,
                    directory_id=COALESCE(NULLIF(excluded.directory_id,''),radio_stations.directory_id),
                    alternate=COALESCE(NULLIF(excluded.alternate,''),radio_stations.alternate)""",
                (url, name, int(saved), directory_id, alternate))
            key = db.execute("SELECT id FROM radio_stations WHERE url=?", (url,)).fetchone()[0]
        return -key

    def edit_station(self, key, name, address, alternate, favorite):
        from .radio import station_url

        name = " ".join(name.split())[:150]
        if not name:
            raise ValueError("Enter a station name.")
        alternate = station_url(alternate) if alternate.strip() else ""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old, directory = db.execute("SELECT url,directory_id FROM radio_stations WHERE id=?", (-key,)).fetchone()
            if address.strip() or not directory or old.startswith(("http://", "https://")):
                address = station_url(address)
            else:
                address = old
            if alternate == address:
                raise ValueError("Choose a different backup address.")
            # A manually replaced address must not be overwritten on directory refresh.
            db.execute("""UPDATE radio_stations SET name=?,url=?,alternate=?,favorite=?,saved=1,
                directory_id=? WHERE id=?""", (name, address, alternate, int(favorite),
                                                directory if address == old else "", -key))

    def move_station(self, key, target):
        """Move to a saved row, adopting its pinned group when crossing the boundary."""
        if key == target:
            return False
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            source, dest = -key, -target
            endpoints = {i: (pin, rank) for i, pin, rank in db.execute(
                "SELECT id,favorite,station_order FROM radio_stations WHERE saved=1 AND id IN (?,?)", (source, dest))}
            if len(endpoints) != 2:
                return False
            pin, start = endpoints[source]
            group, end = endpoints[dest]
            if pin == group and start is not None and end is not None:
                rows = db.execute("""SELECT id,station_order FROM radio_stations
                    WHERE saved=1 AND favorite=? AND station_order BETWEEN ? AND ?
                    ORDER BY station_order""", (pin, min(start, end), max(start, end))).fetchall()
                ranks = [rank for _, rank in rows]
                if len(set(ranks)) == len(rows):
                    ids = [i for i, _ in rows]
                    if start < end:
                        ids.append(ids.pop(0))
                    else:
                        ids.insert(0, ids.pop())
                    db.executemany("UPDATE radio_stations SET station_order=? WHERE id=?", zip(ranks, ids))
                    return True

            # Unranked imports, ties from restored stations, or a change of pinned group.
            rows = db.execute("""SELECT id,station_order FROM radio_stations WHERE saved=1
                ORDER BY favorite DESC,station_order IS NULL,station_order,name COLLATE NOCASE,id""").fetchall()
            old = dict(rows)
            ids = list(old)
            index = ids.index(dest)
            ids.remove(source)
            ids.insert(index, source)
            if pin != group:
                db.execute("UPDATE radio_stations SET favorite=? WHERE id=?", (group, source))
            db.executemany("UPDATE radio_stations SET station_order=? WHERE id=?",
                           ((rank, i) for rank, i in enumerate(ids) if old[i] != rank))
            return True

    def station_links(self, key):
        rows = self.query("SELECT directory_id,alternate FROM radio_stations WHERE id=?", (-key,))
        return rows[0] if rows else ("", "")

    def stations(self):
        return [self.station_track(*row) for row in self.query("""SELECT id,url,name,favorite,rating FROM radio_stations
                    WHERE saved=1 ORDER BY favorite DESC,station_order IS NULL,station_order,name COLLATE NOCASE,id""")]

    def stream_metadata(self, key):
        rows = self.query("SELECT stream_metadata FROM online_details WHERE track=?", (key,))
        return json.loads(rows[0][0]) if rows else {}

    def online_details(self, key):
        rows = self.query("SELECT release_id,lyrics FROM online_details WHERE track=?", (key,))
        return rows[0] if rows else ("", "")

    def lyrics_for(self, key):
        return next(iter(self.query("SELECT attached_lyrics,lyrics FROM online_details WHERE track=?", (key,))), ("", ""))

    def attach_lyrics(self, key, words):
        self.write("""INSERT INTO online_details(track,attached_lyrics,lyrics_choice) VALUES(?,?,'attachment')
            ON CONFLICT(track) DO UPDATE SET attached_lyrics=excluded.attached_lyrics,lyrics_choice='attachment'""", (key, words))

    def choose_lyrics(self, key, source, shift):
        if source not in ("", "attachment", "local", "saved") or not -60000 <= shift <= 60000:
            raise ValueError("Invalid lyrics preference.")
        self.write("""INSERT INTO online_details(track,lyrics_choice,lyrics_shift) VALUES(?,?,?)
            ON CONFLICT(track) DO UPDATE SET lyrics_choice=excluded.lyrics_choice,
            lyrics_shift=excluded.lyrics_shift""", (key, source, shift))

    def recording_id(self, key):
        row = self.query("SELECT recording_id FROM online_details WHERE track=?", (key,))
        return row[0][0] if row else ""

    def local_copies(self, track, canceled):
        """Search local, available files by recording ID or exact normalized tags."""
        def normalized(value):
            return " ".join(unicodedata.normalize("NFKC", value).casefold().split())

        def available(rows):
            matches = []
            for row in rows:
                if canceled.is_set():
                    return []
                candidate = Track(*row)
                try:
                    if Path(candidate.path).is_file():
                        matches.append(candidate)
                except OSError:
                    continue
                if len(matches) >= 12:
                    break
            return matches

        if canceled.is_set():
            return []
        values = tuple(normalized(tag) for tag in (track.artist, track.title, track.album))
        with closing(self.connect()) as db:
            db.set_progress_handler(lambda: int(canceled.is_set()), 1000)
            if recording := self.recording_id(track.id):
                rows = db.execute(f"""SELECT {TRACK_COLUMNS} FROM online_details d
                    JOIN tracks t ON t.id=d.track WHERE d.recording_id=? AND d.recording_id<>'' AND t.server_id='' AND t.missing=0
                    ORDER BY t.id""", (recording,))
                if matches := available(rows):
                    return matches
            if not all(values) or track.duration < 1 or canceled.is_set():
                return []
            db.create_function("match_text", 1, normalized, deterministic=True)
            rows = db.execute(f"""SELECT {TRACK_COLUMNS} FROM tracks t
                WHERE t.server_id='' AND t.missing=0 AND t.duration>0 AND t.duration BETWEEN ? AND ?
                  AND match_text(t.artist)=? AND match_text(t.title)=? AND match_text(t.album)=?
                ORDER BY abs(t.duration-?),t.id""",
                (track.duration-2000, track.duration+2000, *values, track.duration))
            return available(rows)

    def musicbrainz_miss(self, key):
        return bool(self.query("SELECT 1 FROM musicbrainz_misses WHERE query=? AND expires>?", (key, int(time.time()))))

    def remember_musicbrainz_miss(self, key, days):
        now = int(time.time())
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM musicbrainz_misses WHERE expires<=?", (now,))
            db.execute("INSERT OR REPLACE INTO musicbrainz_misses VALUES(?,?)", (key, now + days * 86400))
            db.execute("""DELETE FROM musicbrainz_misses WHERE query IN
                (SELECT query FROM musicbrainz_misses ORDER BY expires DESC, query LIMIT -1 OFFSET 512)""")

    def apply_online_details(self, tracks, *, fields=None, release=None, recording=None, lyrics=None, cover=None,
                             lyrics_provider=None, confirmed_ids=None):
        fields = fields or {}
        allowed = {"title", "artist", "album", "album_artist", "year"}
        if fields.keys() - allowed or any(not isinstance(value, str) or not value.strip() or len(value) > 250
                                           for value in fields.values()):
            raise ValueError("The selected metadata could not be applied.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for track in tracks:
                snapshot = db.execute("SELECT title,artist,album,album_artist,year FROM tracks WHERE id=?",
                                      (track.id,)).fetchone()
                if snapshot != (track.title, track.artist, track.album, track.album_artist, track.year):
                    raise ValueError("The library changed. Open a fresh lookup before applying results.")
                if confirmed_ids is not None:
                    saved = db.execute("SELECT release_id,recording_id FROM online_details WHERE track=?",
                                       (track.id,)).fetchone() or ("", "")
                    if confirmed_ids.get(track.id, ("", "")) != saved:
                        raise ValueError("The saved match changed. Review it again before replacing it.")
                if track.server_id and release is not None:
                    # The catalog row is stable across refreshes of the provider and remote ID.
                    # Store the reviewed match separately from provider credits.
                    db.execute("""INSERT INTO online_details(track,stream_metadata) VALUES(?,?)
                        ON CONFLICT(track) DO UPDATE SET stream_metadata=excluded.stream_metadata""",
                        (track.id, json.dumps(fields)))
                elif fields:
                    db.execute("UPDATE tracks SET " + ",".join(f"{key}=?" for key in fields) + " WHERE id=?",
                               (*fields.values(), track.id))
                if cover is not None:
                    db.execute("UPDATE tracks SET custom_artwork=? WHERE id=?", (cover, track.id))
                if any(value is not None for value in (release, recording, lyrics)):
                    db.execute("""INSERT INTO online_details(track,release_id,recording_id,lyrics)
                        VALUES(?,coalesce(?,''),coalesce(?,''),coalesce(?,''))
                        ON CONFLICT(track) DO UPDATE SET release_id=coalesce(?,online_details.release_id),
                        recording_id=coalesce(?,online_details.recording_id),lyrics=coalesce(?,online_details.lyrics)""",
                        (track.id, release, recording, lyrics, release, recording, lyrics))
                if lyrics is not None and lyrics_provider:
                    db.execute("UPDATE online_details SET lyrics_provider=?,lyrics_choice='saved' WHERE track=?",
                               (lyrics_provider, track.id))

    def file_track_ids(self, path):
        if Path(path).suffix.casefold() == ".cue":
            rows = self.query("SELECT id FROM tracks WHERE cue_path=? AND cue_path<>'' AND missing=0 ORDER BY number,id",
                              (path,))
        else:
            rows = self.query("SELECT id FROM tracks WHERE path=? AND missing=0", (path,))
        return [key for (key,) in rows]

    def track_map(self, keys):
        if not keys:
            return {}
        slots = ", ".join("?" for _ in keys)
        tracks = {row[0]: Track(*row) for row in self.query(f"SELECT {TRACK_COLUMNS} FROM tracks t WHERE t.id IN ({slots})", keys)}
        stations = [-key for key in keys if key < 0]
        if stations:
            slots = ",".join("?" for _ in stations)
            tracks.update({-row[0]: self.station_track(*row) for row in self.query(
                f"SELECT id,url,name,favorite,rating FROM radio_stations WHERE id IN ({slots})", stations)})
        return tracks

    def tracks(self, *, view="", group=None, search="", sort="title", playlist=None, offset=0, limit=PAGE, ids=False, count=False):
        tests = ["t.missing=0"]
        local_only = view not in ("Favorites", "Recently played", "Frequent")
        params = []
        mixed = False
        source = "tracks t"
        order = SORT.get(sort, SORT["title"])
        if playlist is not None:
            details = self.query("SELECT rules FROM playlists WHERE id=?", (playlist,))
            if not details:
                return 0 if count else []
            if details[0][0]:
                for field, operator, value in json.loads(details[0][0]):
                    if field in RULES and operator in ("=", ">=", "<=", "contains"):
                        if operator == "contains":
                            tests.append(f"instr(lower(t.{field}),lower(?)) > 0")
                        else:
                            tests.append(f"t.{field} {operator} ?")
                        params.append(value)
            else:
                local_only = False
                mixed = True
                source = PLAYLIST_JOIN
                tests[0] = "p.playlist=?"
                params.append(playlist)
                order = "p.position, p.id"
        if view == "Favorites":
            tests.append("t.favorite=1")
        elif view == "Recently played":
            tests.append("t.last_played>0")
        elif view == "Frequent":
            tests.append("t.plays>0")
        elif view == "Missing":
            tests[0] = "t.missing<>0"
        elif view == "Duplicates":
            tests.append("""t.content_hash<>'' AND t.content_hash IN
                (SELECT content_hash FROM tracks WHERE content_hash<>'' AND missing=0 GROUP BY content_hash HAVING count(*)>1)""")
            order = "t.content_hash,t.path"
        if group:
            field, value = group
            if field == "album":
                tests.append("t.album=? AND COALESCE(NULLIF(t.album_artist,''),t.artist)=?")
                params.extend(value[:2])
                if len(value) == 3:  # Older saved album links intentionally span all editions.
                    tests.append("coalesce((SELECT release_id FROM online_details WHERE track=t.id),'')=?")
                    params.append(value[2])
            elif field == "folder":
                tests.append("substr(t.path,1,length(?))=? AND instr(substr(t.path,length(?)+1),?)=0")
                folder = value.rstrip(os.sep) + os.sep
                params.extend((folder, folder, folder, os.sep))
            elif field in ("artist", "genre"):
                tests.append(f"instr(' · '||t.{field}||' · ', ' · '||?||' · ') > 0")
                params.append(value)
        if local_only:
            tests.append("t.server_id=''")
        terms, filters = parse_search(search)
        for field, value in filters:
            if field == "rating":
                operator = ">=" if value.endswith("+") else "="
                rating = "coalesce(t.rating,r.rating)" if mixed else "t.rating"
                tests.append(f"{rating} {operator} ?")
                params.append(int(value.rstrip("+")))
            elif field in ("year", "codec"):
                tests.append(f"lower(t.{field})=lower(?)")
                params.append(value)
            elif field == "path":
                path = "COALESCE(NULLIF(t.source_path,''),t.path,r.url)" if mixed else "COALESCE(NULLIF(t.source_path,''),t.path)"
                tests.append(f"instr(lower({path}),lower(?))>0")
                params.append(value)
            else:
                column = "coalesce(t.title,r.name)" if mixed and field == "title" else f"t.{field}"
                tests.append(f"instr(lower({column}),lower(?))>0")
                params.append(value)
        long_terms = [term for term in terms if len(term) >= 3]
        if self.fts and long_terms:
            match = "t.id IN (SELECT rowid FROM track_search WHERE track_search MATCH ?)"
            params.append(" AND ".join('"' + term.replace('"', '""') + '"' for term in long_terms))
            if mixed:
                radio = " AND ".join("instr(lower(r.name||' '||r.url),lower(?))>0" for _ in long_terms)
                match = f"({match} OR ({radio}))"
                params.extend(long_terms)
            tests.append(match)
            terms = [term for term in terms if len(term) < 3]
        search_text = "t.title||' '||t.artist||' '||t.album||' '||t.album_artist||' '||t.genre||' '||t.path"
        if mixed:
            search_text = f"coalesce({search_text},r.name||' '||r.url)"
        for term in terms:
            tests.append(f"instr(lower({search_text}),lower(?))>0")
            params.append(term)
        where = " AND ".join(tests)
        if count:
            return self.query(f"SELECT count(*) FROM {source} WHERE {where}", params)[0][0]
        params.extend((limit, offset))
        columns = "coalesce(p.track,-p.station)" if mixed else "t.id" if ids else TRACK_COLUMNS
        rows = self.query(f"SELECT {columns} FROM {source} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?", params)
        if ids:
            return [row[0] for row in rows]
        if mixed:
            # Use bounded batches even when exporting an entire large playlist.
            keys = [row[0] for row in rows]
            result = []
            for start in range(0, len(keys), PAGE):
                batch = keys[start:start + PAGE]
                lookup = self.track_map(batch)
                result.extend(lookup[key] for key in batch if key in lookup)
            return result
        return [Track(*row) for row in rows]

    def suggest_title(self, search):
        words, filters = parse_search(search)
        if filters or len(words) != 1 or len(words[0]) < 4:
            return ""
        word = words[0].casefold()
        candidates = {}
        for fragment in dict.fromkeys((word[:3], word[-3:])):
            for track in self.tracks(search=fragment, limit=30):
                for part in track.title.split():
                    candidates.setdefault(part.casefold(), part)
        matches = get_close_matches(word, candidates.keys(), n=1, cutoff=.73)
        return candidates[matches[0]] if matches and matches[0] != word else ""

    def nearby_tracks(self, search):
        """Rank a limited sample of indexed candidates only after the exact search."""
        words, filters = parse_search(search)
        if not self.fts or filters or not 1 <= len(words) <= 4 or any(not 3 <= len(word) <= 40 for word in words):
            return []

        def fold(value):
            return "".join(char for char in unicodedata.normalize("NFKD", value.casefold())
                           if not unicodedata.combining(char))

        accents = {"a": "áàâãä", "c": "ç", "e": "éèêë", "i": "íìîï", "n": "ñ",
                   "o": "óòôõö", "u": "úùûü", "y": "ýÿ"}
        normalized = [fold(word) for word in words]
        seeds = dict.fromkeys(word.casefold() for word in words)
        for word in normalized:
            for index in range(len(word) - 2):
                part = word[index:index + 3]
                seeds[part] = None
                if len(word) == 3:
                    for offset, char in enumerate(part):
                        for accent in accents.get(char, ""):
                            seeds[part[:offset] + accent + part[offset + 1:]] = None
        match = " OR ".join('"' + part.replace('"', '""') + '"' for part in list(seeds)[:60])
        rows = self.query("""
            SELECT t.id,t.title,t.artist,t.album,t.path
            FROM track_search JOIN tracks t ON t.id=track_search.rowid
            WHERE track_search MATCH ? AND t.missing=0 AND t.server_id=''
            ORDER BY bm25(track_search,8,5,3,2,0,2), t.id LIMIT 120
        """, (match,))
        ranked = []
        for key, title, artist, album, path in rows:
            tokens = set(re.findall(r"[^\W_]+", fold(f"{title} {artist} {album} {path}")))
            if not tokens:
                continue
            scores = [max((1 if word in token else SequenceMatcher(None, word, token).ratio()
                           for token in tokens if abs(len(token) - len(word)) <= 12), default=0)
                      for word in normalized]
            if min(scores) >= .75:
                ranked.append((-sum(scores), title.casefold(), key))
        return [key for _, _, key in sorted(ranked)[:45]]

    def local_counts(self):
        """Use the same credit and release boundaries as the album browser."""
        return self.query("""SELECT coalesce(sum(n),0),count(nullif(album,'')) FROM (
            SELECT t.album,count(*) AS n FROM tracks t LEFT JOIN online_details d ON d.track=t.id
            WHERE missing=0 AND server_id=''
            GROUP BY t.album,coalesce(nullif(t.album_artist,''),t.artist),coalesce(d.release_id,''))""")[0]

    def edition_key(self, key):
        """Discs share an edition. Unconfirmed tracks never inherit a confirmed match."""
        rows = self.query("""SELECT album, coalesce(nullif(album_artist,''),artist),coalesce(d.release_id,'')
            FROM tracks t LEFT JOIN online_details d ON d.track=t.id WHERE t.id=?""", (key,))
        return rows[0] if rows else None

    def albums(self, limit=8, offset=0, search="", sort="added", artist=None, *, editions=False, discography=False):
        order = {
            "added": "max(added) DESC, max(id) DESC",
            "title": "album COLLATE NOCASE, credit COLLATE NOCASE",
            "popular": "sum(plays) DESC, max(last_played) DESC",
        }.get(sort, "max(added) DESC, max(id) DESC")
        # Avoid lowercasing and concatenating every row when simply browsing.
        match = " AND instr(lower(album||' '||artist||' '||album_artist),lower(?))>0" if search else ""
        params = (search,) if search else ()
        release = ", coalesce(d.release_id,'') AS edition" if editions else ""
        if discography:
            release += ", min(release_type='single'), sum(plays), max(last_played)"
        join = "LEFT JOIN online_details d ON d.track=tracks.id" if editions else ""
        group = ",edition" if editions else ""
        return self.query(f"""
            SELECT album, COALESCE(NULLIF(album_artist,''),artist) AS credit, max(COALESCE(NULLIF(custom_artwork,''),artwork)), count(*){release}
            FROM tracks {join} WHERE missing=0 AND server_id='' AND album<>''{match}
              AND (? IS NULL OR instr(' · '||artist||' · ', ' · '||?||' · ')>0 OR album_artist=?)
            GROUP BY album,credit{group} ORDER BY {order}{group} LIMIT ? OFFSET ?
        """, (*params, artist, artist, artist, limit, offset))

    def groups(self, field, limit=PAGE, offset=0, *, with_art=False, search="", sort="title"):
        order = ("total DESC, " if sort == "count" else "") + "name COLLATE NOCASE, name"
        match = " AND instr(lower(name),lower(?))" if search else ""
        params = (search, limit, offset) if search else (limit, offset)
        if field == "folder":
            # Strip the basename without imposing a filesystem query per indexed track.
            with closing(self.connect()) as db:
                db.create_function("dirname", 1, os.path.dirname, deterministic=True)
                return db.execute(f"""SELECT dirname(path) AS name, count(*) AS total FROM tracks
                    WHERE missing=0 AND server_id=''{match}
                    GROUP BY 1 ORDER BY {order} LIMIT ? OFFSET ?""", params).fetchall()
        if field not in ("artist", "genre"):
            return []
        # Most tracks have a single credit. Emit that credit directly and
        # recurse only for the additional names on a collaboration.
        # Carry only the candidate track ID, then resolve one cover per group.
        # A newer track without art must not hide an earlier usable cover.
        candidate = ", CASE WHEN custom_artwork<>'' OR artwork<>'' THEN id END" if with_art else ""
        column = ", cover_id" if with_art else ""
        cover = """, coalesce((SELECT coalesce(nullif(custom_artwork,''),artwork)
                               FROM tracks WHERE id=grouped.art_id),'')""" if with_art else ""
        artwork = ", max(cover_id) AS art_id" if with_art else ""
        groups = f"""SELECT name, count(DISTINCT id) AS total{artwork} FROM tokens
                     WHERE name IS NOT NULL{match}
                     GROUP BY name ORDER BY {order} LIMIT ? OFFSET ?"""
        if with_art:
            groups = f"SELECT name, total{cover} FROM ({groups}) AS grouped ORDER BY {order}"
        return self.query(f"""WITH RECURSIVE tokens(id, name, rest{column}) AS (
                SELECT id,
                       CASE WHEN pos=0 THEN {field} ELSE nullif(substr({field},1,pos-1),'') END,
                       CASE WHEN pos=0 THEN '' ELSE substr({field},pos+3)||' · ' END{candidate}
                FROM (SELECT id, {field}, instr({field},' · ') AS pos, custom_artwork, artwork
                      FROM tracks WHERE missing=0 AND server_id='')
                UNION ALL
                SELECT id, nullif(substr(rest,1,instr(rest,' · ')-1),''), substr(rest,instr(rest,' · ')+3){column}
                FROM tokens WHERE rest<>''
            ) {groups}""", params)

    def playlist_items(self, key):
        return self.query(f"""SELECT p.id,coalesce(p.track,-p.station),coalesce(t.title,r.name),
            coalesce(t.artist,''),coalesce(t.missing,0) FROM {PLAYLIST_JOIN}
            WHERE p.playlist=? ORDER BY p.position,p.id""", (key,))

    @staticmethod
    def playlist_entry(playlist, key, position):
        return (playlist, key, None, position) if key > 0 else (playlist, None, -key, position)

    def playlist_add(self, playlist, track_ids):
        track_ids = tuple(track_ids)
        if not track_ids:
            return
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            original = self.playlist_order(db, playlist)
            position = db.execute("SELECT coalesce(max(position)+1,0) FROM playlist_tracks WHERE playlist=?", (playlist,)).fetchone()[0]
            db.executemany(PLAYLIST_INSERT,
                           (self.playlist_entry(playlist, key, position + index) for index, key in enumerate(track_ids)))
            self.save_playlist_edit(db, playlist, original, self.playlist_order(db, playlist))

    def playlist_reorder(self, playlist, item_ids, remove=(), *, expected=None):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT id,coalesce(track,-station),position FROM playlist_tracks
                               WHERE playlist=? ORDER BY position,id""", (playlist,)).fetchall()
            original = [(key, track) for key, track, _ in rows]
            positions = {key: pos for key, _, pos in rows}
            tracks = dict(original)
            if expected is not None and tuple(tracks) != tuple(expected):
                return False
            if len(item_ids) != len(set(item_ids)) or set(item_ids) != set(tracks) - set(remove):
                return False
            committed = [(key, tracks[key]) for key in item_ids]
            if committed == original:
                return True
            db.executemany("DELETE FROM playlist_tracks WHERE playlist=? AND id=?", ((playlist, key) for key in remove))
            db.executemany("UPDATE playlist_tracks SET position=? WHERE playlist=? AND id=?",
                           ((index, playlist, key) for index, key in enumerate(item_ids) if positions[key] != index))
            self.save_playlist_edit(db, playlist, original, committed)
            return True

    @staticmethod
    def save_playlist_edit(db, playlist, original, committed):
        db.execute("INSERT OR REPLACE INTO playlist_undo(playlist,original,committed,undone) VALUES(?,?,?,0)",
                   (playlist, json.dumps(original), json.dumps(committed)))

    @staticmethod
    def playlist_order(db, playlist):
        return db.execute("SELECT id,coalesce(track,-station) FROM playlist_tracks WHERE playlist=? ORDER BY position,id",
                          (playlist,)).fetchall()

    def can_undo_playlist(self, playlist, *, redo=False):
        return bool(self.query("SELECT 1 FROM playlist_undo WHERE playlist=? AND undone=?", (playlist, int(redo))))

    def undo_playlist(self, playlist, *, redo=False):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            saved = db.execute("SELECT original,committed FROM playlist_undo WHERE playlist=? AND undone=?",
                               (playlist, int(redo))).fetchone()
            actual = self.playlist_order(db, playlist)
            if not saved or json.dumps(actual) != saved[0 if redo else 1]:
                return False
            target = json.loads(saved[1 if redo else 0])
            kept = dict(actual)
            missing = {track for key, track in target if kept.get(key) != track}
            for track in missing:
                table = "radio_stations" if track < 0 else "tracks"
                if not db.execute(f"SELECT 1 FROM {table} WHERE id=?", (abs(track),)).fetchone():
                    return False
            selected = dict(target)
            db.executemany("DELETE FROM playlist_tracks WHERE playlist=? AND id=?",
                           ((playlist, key) for key, track in actual if selected.get(key) != track))
            restored = []
            for position, (key, track) in enumerate(target):
                if kept.get(key) == track:
                    db.execute("UPDATE playlist_tracks SET position=? WHERE playlist=? AND id=?", (position, playlist, key))
                else:
                    key = db.execute(PLAYLIST_INSERT, self.playlist_entry(playlist, track, position)).lastrowid
                restored.append((key, track))
            column = "committed" if redo else "original"
            db.execute(f"UPDATE playlist_undo SET {column}=?,undone=? WHERE playlist=?",
                       (json.dumps(restored), int(not redo), playlist))
            return True

    def mark_played(self, track_id, playback_id=""):
        now = time.time_ns()
        with closing(self.connect()) as db, db:
            found = db.execute("UPDATE tracks SET plays=plays+1,last_played=? WHERE id=?", (now, track_id))
            if found.rowcount:
                return db.execute("INSERT INTO listening_events(track,played_at,playback_id) VALUES(?,?,?)",
                                  (track_id, now, playback_id)).lastrowid
        return None

    def listening_history(self, offset=0, limit=PAGE):
        return [(track, occurred) for _, track, occurred in self.history_events(offset, limit)]

    def history_events(self, offset=0, limit=PAGE):
        rows = self.query(f"""SELECT e.id,{TRACK_COLUMNS},e.played_at
            FROM listening_events e JOIN tracks t ON t.id=e.track
            ORDER BY e.played_at DESC,e.id DESC LIMIT ? OFFSET ?""", (limit, offset))
        return [(row[0], Track(*row[1:-1]), row[-1]) for row in rows]

    def remove_history_events(self, ids):
        ids = tuple(set(ids))
        if not ids:
            return
        slots = ",".join("?" for _ in ids)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            affected = db.execute(f"""SELECT track,count(*),max(played_at) FROM listening_events
                WHERE id IN ({slots}) GROUP BY track""", ids).fetchall()
            db.execute(f"DELETE FROM listening_events WHERE id IN ({slots})", ids)
            db.executemany("""UPDATE tracks SET plays=max(0,plays-?),
                last_played=CASE WHEN last_played=? THEN coalesce(
                    (SELECT max(played_at) FROM listening_events WHERE track=tracks.id),0) ELSE last_played END
                WHERE id=?""", ((count, latest, key) for key, count, latest in affected))

    def clear_history(self):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM listening_events")
            db.execute("UPDATE tracks SET plays=0,last_played=0 WHERE plays<>0 OR last_played<>0")

    def rate(self, track_id, rating):
        if type(rating) is not int or not 0 <= rating <= 5:
            raise ValueError("Rating must be from zero to five.")
        table = "radio_stations" if track_id < 0 else "tracks"
        self.write(f"UPDATE {table} SET rating=? WHERE id=?", (rating, abs(track_id)))

    def replaygain(self, track_id):
        rows = self.query("""SELECT r.track_gain,r.track_peak,r.album_gain,r.album_peak,r.album_key
            FROM replaygain r JOIN tracks t ON t.id=r.track
            WHERE t.id=? AND t.mtime=r.mtime AND t.size=r.size AND t.missing=0""", (track_id,))
        return rows[0] if rows else None

    def cache_artwork(self, source):
        with Path(source).open("rb") as image:
            data = image.read(ART_LIMIT + 1)
        return self.store_artwork(data)

    def store_artwork(self, data):
        if not data or len(data) > ART_LIMIT:
            raise ValueError("Choose an image no larger than 8 MiB.")
        key = hashlib.sha256(data).hexdigest()
        target = self.artwork / key
        if not target.exists():
            target.write_bytes(data)
        return key

    def library_health(self, stopped):
        """Read the index only. Never probe mounted storage or hash files here."""
        with closing(self.connect()) as db:
            db.set_progress_handler(lambda: int(stopped()), 2000)
            try:
                return db.execute("""SELECT count(*),count(*) FILTER (WHERE missing),
                    count(*) FILTER (WHERE NOT missing AND artwork='' AND custom_artwork=''),
                    count(*) FILTER (WHERE NOT missing AND (artist='' OR album='')),
                    count(*) FILTER (WHERE NOT missing AND content_hash IN (
                        SELECT content_hash FROM tracks WHERE content_hash<>'' AND missing=0
                        AND server_id='' AND cue_path='' GROUP BY content_hash HAVING count(*)>1))
                    FROM tracks WHERE server_id=''""").fetchone()
            except sqlite3.OperationalError:
                if not stopped():
                    raise
                return None

    def find_duplicates(self, stopped):
        # Only read files whose lengths match another indexed track.
        candidates = self.query("""SELECT id,path,size,mtime,content_hash FROM tracks
            WHERE missing=0 AND server_id='' AND cue_path='' AND size IN
                (SELECT size FROM tracks WHERE missing=0 AND server_id='' AND cue_path='' GROUP BY size HAVING count(*)>1)""")
        with closing(self.connect()) as db:
            for key, name, size, mtime, digest in candidates:
                if stopped():
                    break
                path = Path(name)
                try:
                    before = path.stat()
                    if (before.st_size, before.st_mtime_ns) != (size, mtime):
                        if digest:
                            with db:
                                db.execute("UPDATE tracks SET content_hash='' WHERE id=? AND content_hash=?", (key, digest))
                        continue
                    if digest:
                        continue
                    digest = file_digest(path, before, stopped)
                    if digest:
                        with db:
                            db.execute("UPDATE tracks SET content_hash=? WHERE id=? AND size=? AND mtime=?",
                                       (digest, key, size, mtime))
                except OSError:
                    continue
        return self.tracks(view="Duplicates", count=True)

    def verify_files(self, stopped):
        cues = {}

        def status(path, source, number):
            state = source_status(path, source)
            if state != AVAILABLE or not source:
                return state
            if path not in cues:
                try:
                    cues[path] = {item.number for item in read_cue(path).tracks}
                except (OSError, ValueError):
                    cues[path] = None
            return OFFLINE if cues[path] is None else AVAILABLE if number in cues[path] else MISSING

        with closing(self.connect()) as db:
            rows = db.execute("""SELECT id,COALESCE(NULLIF(cue_path,''),path),missing,source_path,number
                FROM tracks WHERE server_id='' ORDER BY id""")
            return update_availability(db, rows, status, stopped)

    def prepare_root_relink(self, original, replacement, stopped, *, portable=False):
        original_key = str(original)
        if portable:
            from .portable import foreign_path

            original = foreign_path(original_key, allow_root=True)
            separator = "\\" if isinstance(original, PureWindowsPath) and "\\" in original_key else "/"
        else:
            original = Path(original)
            original_key = str(original)
            separator = os.sep
        replacement = Path(replacement).resolve(strict=True)
        source_type = type(original)
        if (not replacement.is_dir() or original == replacement or original in replacement.parents
                or replacement in original.parents):
            raise ValueError("Choose a different folder outside the original location.")
        low, high = path_range(original_key, separator)
        missing = review = 0
        matches = []
        checks = {}
        sheets = {}
        hashes = {}
        resolved_names = set()
        with closing(self.connect()) as db:
            after = low
            while not stopped():
                rows = db.execute("""SELECT id,path,size,mtime,content_hash,source_path,cue_path,number,segment_start
                    FROM tracks WHERE path>? AND path<? ORDER BY path LIMIT 128""", (after, high)).fetchall()
                if not rows:
                    break
                for key, name, size, mtime, digest, source, cue, number, start in rows:
                    if stopped():
                        return None
                    after = name
                    try:
                        target = replacement.joinpath(*source_type(source or name).relative_to(original).parts)
                        cue_target = replacement.joinpath(*source_type(cue).relative_to(original).parts) if cue else None
                        if not target.resolve().is_relative_to(replacement):
                            raise ValueError()
                        info = target.stat()
                        if not stat_mode.S_ISREG(info.st_mode) or info.st_size != size:
                            raise ValueError()
                        snapshot = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                        if target in checks and checks[target] != snapshot:
                            raise ValueError()
                        if digest and target not in hashes:
                            hashes[target] = file_digest(target, info, stopped)
                            if fingerprint(target) != snapshot:
                                raise ValueError()
                        verified = hashes.get(target) == digest if digest else info.st_mtime_ns == mtime
                        new_name = str(target)
                        identity = file_key(info)
                        cue_snapshot = None
                        if cue_target:
                            if not cue_target.resolve().is_relative_to(replacement):
                                raise ValueError()
                            cue_snapshot = fingerprint(cue_target)
                            if cue_target in checks and checks[cue_target] != cue_snapshot:
                                raise ValueError()
                            if cue_target not in sheets:
                                sheets[cue_target] = {row.number: row for row in read_cue(cue_target).tracks}
                            segment = sheets[cue_target].get(number)
                            if segment is None or segment.source != target.resolve() or segment.start != start:
                                raise ValueError()
                            if fingerprint(cue_target) != cue_snapshot:
                                raise ValueError()
                            new_name = f"{cue_target}#sonora-track={number:02d}"
                            identity = f"{cue_snapshot[0]:x}:{cue_snapshot[1]:x}" if cue_snapshot[1] else ""
                        if (not verified or new_name in resolved_names or
                                db.execute("SELECT 1 FROM tracks WHERE path=?", (new_name,)).fetchone()):
                            raise ValueError()
                    except FileNotFoundError:
                        missing += 1
                    except (OSError, ValueError):
                        review += 1
                    else:
                        matches.append(FolderRelinkMatch(key, name, size, mtime, digest, new_name, identity,
                                                        info.st_mtime_ns, str(target) if cue else "",
                                                        str(cue_target) if cue_target else ""))
                        resolved_names.add(new_name)
                        checks[target] = snapshot
                        if cue_snapshot is not None:
                            checks[cue_target] = cue_snapshot
        return None if stopped() else FolderRelinkPreview(
            original_key, replacement, (low, high), tuple(matches), tuple(checks.items()), missing, review)

    def apply_root_relink(self, preview, stopped):
        skipped = preview.missing + preview.review
        if not preview.matches:
            return 0, skipped, stopped()
        for target, snapshot in preview.checks:
            if stopped():
                return 0, skipped, True
            try:
                valid = fingerprint(target) == snapshot
            except OSError:
                valid = False
            if not valid:
                raise ValueError("A replacement file changed after preview. Review the folder again.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for match in preview.matches:
                if stopped():
                    db.rollback()
                    return 0, skipped, True
                changed = db.execute("""UPDATE OR IGNORE tracks SET path=?,file_key=?,mtime=?,source_path=?,cue_path=?,missing=0
                    WHERE id=? AND path=? AND size=? AND mtime=? AND content_hash=?""",
                    (match.target, match.identity, match.target_mtime, match.source, match.cue,
                     match.key, match.original, match.size, match.mtime, match.digest)).rowcount
                if changed != 1:
                    raise ValueError("The library changed after preview. Review the folder again.")
            db.execute("INSERT OR IGNORE INTO roots(path) VALUES(?)", (str(preview.replacement),))
            if not db.execute("SELECT 1 FROM tracks WHERE path>? AND path<? LIMIT 1", preview.original_range).fetchone():
                db.execute("DELETE FROM roots WHERE path=?", (preview.original,))
            if stopped():
                db.rollback()
                return 0, skipped, True
        return len(preview.matches), skipped, False

    def remap_root(self, original, replacement, stopped):
        preview = self.prepare_root_relink(original, replacement, stopped)
        return self.apply_root_relink(preview, stopped) if preview else (0, 0, True)

    def prepare_relink(self, key, replacement, gst, stopped):
        track = self.track(key)
        if not track or not track.missing or track.cue_path or path_status(Path(track.path)) == AVAILABLE:
            raise ValueError("Select an unavailable file track. Use folder relinking for CUE albums.")
        target = Path(replacement).resolve(strict=True)
        if target.suffix.lower() not in AUDIO or path_status(target) != AVAILABLE:
            raise ValueError("Choose a readable local audio file.")
        if self.query("SELECT 1 FROM tracks WHERE path=?", (str(target),)):
            raise ValueError("This path already has a library entry. Both entries were kept.")
        before = fingerprint(target)
        known = self.query("SELECT content_hash FROM tracks WHERE id=?", (key,))
        if not known:
            raise ValueError("The library entry changed during review. Open a new preview.")
        digest, = known[0]
        if digest and file_digest(target, target.stat(), stopped) != digest:
            if stopped():
                return None
            raise ValueError("The replacement does not match the previously verified file contents.")
        gst.Gst.init(None)
        try:
            values = track_values(target, gst.GstPbutils.Discoverer.new(5 * gst.Gst.SECOND), self.artwork)
        except gst.GLib.Error as exc:
            raise ValueError(exc.message) from exc
        if stopped():
            return None
        if before != fingerprint(target):
            raise ValueError("The replacement changed during review. Open a new preview.")
        if (track.rate, track.channels, track.codec) != (values["rate"], values["channels"], values["codec"]) or (
                not track.duration or abs(track.duration - values["duration"]) > 50):
            raise ValueError("The replacement's codec, sample rate, channels, or duration differ from the original.")
        return RelinkPreview(track, target, before, values["title"], values["artist"], values["duration"], bool(digest))

    def apply_relink(self, preview):
        track, target = preview.track, preview.target
        if path_status(Path(track.path)) == AVAILABLE or fingerprint(target) != preview.snapshot:
            raise ValueError("The file changed during review. Open a new preview.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM tracks WHERE path=?", (str(target),)).fetchone():
                raise ValueError("The file or library changed during review. Open a new preview.")
            device, inode, size, mtime, _ = preview.snapshot
            identity = f"{device:x}:{inode:x}" if inode else ""
            updated = db.execute("""UPDATE tracks SET path=?,file_key=?,size=?,mtime=?,missing=0
                WHERE id=? AND path=? AND missing<>0 AND cue_path=''""",
                (str(target), identity, size, mtime, track.id, track.path))
            if not updated.rowcount:
                raise ValueError("The library entry changed during review. Open a new preview.")
            if not preview.matched_hash:
                db.execute("DELETE FROM replaygain WHERE track=?", (track.id,))

    def prune_artwork(self, stopped):
        referenced = {key for (key,) in self.query("""SELECT artwork FROM tracks WHERE artwork<>''
            UNION SELECT custom_artwork FROM tracks WHERE custom_artwork<>''
            UNION SELECT artwork FROM server_covers
            UNION SELECT cover FROM playlists WHERE cover<>''""")}
        referenced.update(self.setting("artist_photos", {}).values())
        saved = count = 0
        cutoff = time.time() - 86400
        for path in self.artwork.iterdir():
            if stopped():
                break
            if path.name not in referenced and re.fullmatch(r"[a-f0-9]{64}", path.name):
                try:
                    stat = path.stat()
                    if stat.st_mtime < cutoff and path.is_file():
                        path.unlink()
                        saved += stat.st_size
                        count += 1
                except FileNotFoundError:
                    continue
        return count, saved

    def configure(self, key, value):
        self.write("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(value)))

    def setting(self, key, default=None):
        values = self.query("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(values[0][0]) if values else default

    def session_settings(self):
        return {key: json.loads(value) for key, value in self.query(
            "SELECT key,value FROM settings WHERE key IN ('session','preferences','pins','play_offset','update_last_check')")}

    def export(self, destination):
        with closing(self.connect()) as db, closing(sqlite3.connect(destination)) as backup:
            db.backup(backup)


SEARCH_TOKEN = re.compile(r'(?:[^\s"]+|"[^"]*")+')
FILTERS = {"artist", "album", "genre", "title", "codec", "year", "rating", "path"}


def parse_search(search):
    terms, filters = [], []
    for token in SEARCH_TOKEN.findall(search):
        field, separator, value = token.partition(":")
        field = field.casefold()
        if separator and field in FILTERS and value:
            value = value.strip('"')
            if field == "rating" and not re.fullmatch(r"[0-5]\+?", value):
                terms.append(token)
            elif value:
                filters.append((field, value))
        else:
            terms.extend(token.strip('"').split())
    return terms, filters


def availability_rows(db, path, skipped):
    """Seek past untouched subtrees using the catalog's path index."""
    query = """SELECT id,COALESCE(NULLIF(cue_path,''),path),missing,source_path,number
               FROM tracks WHERE path>=? AND path<?"""
    start, end = path_range(path)
    for low, high in sorted(map(path_range, skipped)):
        yield from db.execute(query, (start, low))
        start = high
    yield from db.execute(query, (start, end))


def update_availability(db, rows, status, stopped):
    changed = 0
    rows = iter(rows)
    while batch := list(islice(rows, 128)):
        updates = []
        for key, filename, previous, *source in batch:
            if stopped():
                break
            state = status(Path(filename), *source)
            if state != previous:
                updates.append((state, key, previous))
        if updates:
            with db:
                db.executemany("UPDATE tracks SET missing=? WHERE id=? AND missing=?", updates)
        changed += len(updates)
        if stopped():
            break
    return changed


def source_status(path, source):
    status = path_status(path)
    return max(status, path_status(Path(source))) if source else status


def moved_track(db, path, info, identity, stopped):
    if identity:
        same_file = db.execute("""SELECT id,path FROM tracks
                               WHERE file_key=? AND file_key<>'' AND size=? AND mtime=? AND cue_path=''""",
                               (identity, info.st_size, info.st_mtime_ns)).fetchall()
        if same_file:
            if len(same_file) == 1 and path_status(Path(same_file[0][1])) != AVAILABLE:
                return same_file[0]
            if sum(path_status(Path(name)) != AVAILABLE for _, name in same_file) > 1:
                return ()
            return None
    known = db.execute("""SELECT id,path,content_hash FROM tracks
        WHERE size=? AND content_hash<>'' LIMIT 33""", (info.st_size,)).fetchall()
    if not known or len(known) > 32:
        return None
    candidates = [(key, name, digest) for key, name, digest in known if path_status(Path(name)) == MISSING]
    if not candidates:
        return None
    digest = file_digest(path, info, stopped)
    matches = [(key, name) for key, name, original in candidates if digest == original]
    return matches[0] if len(matches) == 1 else (() if matches else None)


def scan(catalog: Catalog, paths: Iterable[str], gst, notify: Callable, stopped: Callable, *,
         watched=(), register=None, roots=(), targeted=False, on_availability=None):
    """Use a single background writer. Traversal errors never mark indexed files missing."""
    gst.Gst.init(None)
    discover = gst.GstPbutils.Discoverer.new(5 * gst.Gst.SECOND)
    added = unchanged = failed = 0
    errors = []
    pending = []
    restored = []
    now = time.time_ns()
    imported = set()
    unreadable = set()
    cue_tracks = {}
    watched = {Path(name) for name in watched}
    requested = set()

    def watch(directories):
        if not register:
            return
        new = [item for item in directories if item not in watched and item not in requested
               and any(item.is_relative_to(root) for root in roots) and not item.is_symlink()]
        for start in range(0, len(new), 128):
            if stopped():
                break
            register(new[start:start + 128])
        requested.update(new)

    with closing(catalog.connect()) as db:
        def flush():
            if not (pending or restored):
                return
            with db:
                if pending:
                    keys = tuple(pending[0])
                    columns = ",".join(keys)
                    values = ",".join(":" + key for key in keys)
                    updates = ",".join(f"{key}=excluded.{key}" for key in keys if key not in ("path", "added"))
                    db.executemany(f"INSERT INTO tracks ({columns}) VALUES ({values}) ON CONFLICT(path) DO UPDATE SET {updates}", pending)
                db.executemany("UPDATE tracks SET missing=0,file_key=? WHERE path=?", restored)
            pending.clear()
            restored.clear()

        def index(path):
            nonlocal added, unchanged, failed
            path = path.absolute()
            if path.suffix.lower() == ".cue":
                index_cue(path)
                return
            if path in imported or path.suffix.lower() not in AUDIO:
                return
            imported.add(path)
            try:
                stat = path.stat()
                if not stat_mode.S_ISREG(stat.st_mode):
                    unreadable.add(path)
                    return
                identity = file_key(stat)
                existing = db.execute("SELECT mtime,size,missing,file_key FROM tracks WHERE path=?", (str(path),)).fetchone()
                if existing and existing[:2] == (stat.st_mtime_ns, stat.st_size) and existing[3] in ("", identity):
                    if existing[2] or existing[3] != identity:
                        restored.append((identity, str(path)))
                        if len(restored) >= 128:
                            flush()
                    unchanged += 1
                    return
                if existing is None:
                    moved = moved_track(db, path, stat, identity, stopped)
                    if moved == ():
                        raise ValueError("Multiple unavailable tracks match. Use Review replacement on the correct entry in Missing files.")
                    if moved:
                        with db:
                            updated = db.execute("""UPDATE OR IGNORE tracks SET path=?,file_key=?,mtime=?,missing=0
                                WHERE id=? AND path=?""", (str(path), identity, stat.st_mtime_ns, *moved))
                        if updated.rowcount:
                            added += 1
                            return
                if stopped():
                    return
                values = track_values(path, discover, catalog.artwork)
                pending.append(dict(path=str(path), mtime=stat.st_mtime_ns, size=stat.st_size, added=now, missing=0,
                                    content_hash="", file_key=identity, **values))
                added += 1
                if len(pending) >= 32:
                    flush()
                if added % 8 == 0:
                    notify(added, unchanged, failed)
            except (OSError, ValueError, gst.GLib.Error) as exc:
                unreadable.add(path)
                failed += 1
                if len(errors) < 10:
                    errors.append(f"{path.name}: {exc}")

        def index_cue(path):
            nonlocal added, unchanged, failed
            if path in imported:
                return
            imported.add(path)
            try:
                sheet = read_cue(path)
                if stopped():
                    return
                sources = {}
                for source in dict.fromkeys(track.source for track in sheet.tracks):
                    if stopped():
                        return
                    index(source)
                    flush()
                    row = db.execute(f"SELECT {TRACK_COLUMNS},mtime,size FROM tracks t WHERE t.path=? AND t.missing=0",
                                     (str(source),)).fetchone()
                    if row is None or path_status(source) != AVAILABLE:
                        raise ValueError(f"CUE audio source is unavailable: {source.name}")
                    sources[source] = (Track(*row[:-2]), row[-2], row[-1])
                starts = {}
                values = []
                identity = file_key(path.stat())
                for item in reversed(sheet.tracks):
                    physical, mtime, size = sources[item.source]
                    end = starts.get(item.source, 0)
                    starts[item.source] = item.start
                    duration = (end or physical.duration * 1_000_000) - item.start
                    if duration <= 0 or end > physical.duration * 1_000_000:
                        raise ValueError(f"Track {item.number:02d} is outside the audio source.")
                    values.append(dict(
                        path=f"{path}#sonora-track={item.number:02d}", cue_path=str(path), number=item.number,
                        source_path=str(item.source), segment_start=item.start, segment_end=end,
                        title=item.title or f"Track {item.number:02d}", album=sheet.title or physical.album or path.stem,
                        artist=item.artist or sheet.artist or physical.artist,
                        album_artist=sheet.artist or physical.album_artist, genre=physical.genre, year=physical.year,
                        disc=physical.disc, duration=duration // 1_000_000, codec=physical.codec, rate=physical.rate,
                        depth=physical.depth, channels=physical.channels, bitrate=physical.bitrate,
                        artwork=physical.artwork, mtime=mtime, size=size, added=now, missing=0, file_key=identity,
                    ))
                with db:
                    for value in values:
                        key = value["path"]
                        if not db.execute("SELECT 1 FROM tracks WHERE path=?", (key,)).fetchone() and identity:
                            candidates = db.execute("""SELECT id,cue_path FROM tracks
                                WHERE cue_path<>'' AND file_key=? AND number=? LIMIT 2""",
                                                    (identity, value["number"])).fetchall()
                            if len(candidates) == 1 and path_status(Path(candidates[0][1])) != AVAILABLE:
                                db.execute("UPDATE tracks SET path=? WHERE id=?", (key, candidates[0][0]))
                        db.execute("""DELETE FROM replaygain WHERE track IN (SELECT id FROM tracks WHERE path=:path
                            AND (source_path<>:source_path OR segment_start<>:segment_start OR segment_end<>:segment_end))""", value)
                        columns = ",".join(value)
                        params = ",".join(":" + column for column in value)
                        changes = ",".join(f"{column}=excluded.{column}" for column in value if column not in ("path", "added"))
                        changed = " OR ".join(f"tracks.{column} IS NOT excluded.{column}"
                                              for column in value if column not in ("path", "added"))
                        result = db.execute(f"""INSERT INTO tracks({columns}) VALUES({params})
                            ON CONFLICT(path) DO UPDATE SET {changes} WHERE {changed}""", value)
                        added += result.rowcount
                        unchanged += 1 - result.rowcount
                    numbers = tuple(item.number for item in sheet.tracks)
                    slots = ",".join("?" for _ in numbers)
                    removed = db.execute(f"UPDATE tracks SET missing=1 WHERE cue_path=? AND missing<>1 AND number NOT IN ({slots})",
                                         (str(path), *numbers))
                    if removed.rowcount and on_availability:
                        on_availability()
                cue_tracks[path] = frozenset(numbers)
            except (OSError, ValueError, gst.GLib.Error) as exc:
                failed += 1
                if len(errors) < 10:
                    errors.append(f"{path.name}: {exc}")

        for name in paths:
            if stopped():
                break
            path = Path(name).expanduser().resolve()
            if targeted and (path != Path(name) or not any(path.is_relative_to(root) for root in roots)):
                continue
            if path.is_dir():
                watch([path])
                # Only descend into new subtrees on an event. Existing children
                # have their own notifications, possibly in this same batch.
                skipped = set()
                traversal_errors = []
                visited = set()
                for root, directories, names in os.walk(path, onerror=traversal_errors.append):
                    folder = Path(root)
                    visited.add(folder)
                    if targeted and folder == path:
                        skipped = {folder / child for child in directories if folder / child in watched}
                        directories[:] = [child for child in directories if folder / child not in skipped]
                    directories.sort()
                    watch([folder / child for child in directories])
                    for name in sorted(names):
                        if stopped():
                            break
                        index(Path(root) / name)
                    if stopped():
                        break
                flush()
                failed += len(traversal_errors)
                errors.extend(str(error) for error in traversal_errors[: max(0, 10 - len(errors))])
                if not traversal_errors and not stopped():
                    rows = availability_rows(db, path, skipped)

                    def status(file, source, number):
                        if source:
                            if file in cue_tracks and number not in cue_tracks[file]:
                                return MISSING
                            return source_status(file, source)
                        if file in unreadable:
                            return path_status(file)
                        if file in imported:
                            return AVAILABLE
                        return MISSING if file.parent in visited else path_status(file)

                    if update_availability(db, rows, status, stopped) and on_availability:
                        on_availability()
            elif path.is_file():
                index(path)
            else:
                if db.execute("SELECT 1 FROM roots WHERE path=?", (str(path),)).fetchone():
                    with db:
                        result = db.execute("UPDATE tracks SET missing=? WHERE path>=? AND path<? AND missing=0",
                                            (OFFLINE, *path_range(path)))
                        if result.rowcount and on_availability:
                            on_availability()
                failed += 1
                if len(errors) < 10:
                    errors.append(f"{path.name}: location unavailable")
        flush()
    return added, unchanged, failed, errors


def read_playlist(file):
    paths = []
    file = Path(file).resolve()
    for raw in file.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "[")):
            continue
        if file.suffix.lower() == ".pls":
            key, _, line = line.partition("=")
            if not re.fullmatch(r"File\d+", key, re.IGNORECASE):
                continue
        if "://" in line:
            from urllib.parse import urlsplit
            from urllib.request import url2pathname
            url = urlsplit(line)
            if url.scheme != "file" or url.netloc not in ("", "localhost"):
                continue
            line = url2pathname(url.path)
        path = Path(line).expanduser()
        paths.append(str((file.parent / path).resolve()))
    return paths
