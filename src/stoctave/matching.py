"""Catalog-only suggestions. A matching title alone never confirms identity."""
from time import time


def recording_candidates(db, recording, artist, title):
    if recording:
        rows = db.query("""SELECT t.id,t.server_id FROM online_details d JOIN tracks t ON t.id=d.track
            WHERE d.recording_id=? AND d.recording_id<>'' AND t.missing=0 ORDER BY t.server_id<>'',t.id LIMIT 24""", (recording,))
        if rows:
            local = [key for key, server in rows if not server]
            return local or [key for key, _ in rows], True
    if not artist or not title:
        return [], False
    search = '"' + title.replace('"', " ") + '"'
    rows = db.tracks(search=search, limit=24)
    return [track.id for track in rows if not track.missing and track.title.casefold() == title.casefold()
            and track.artist.casefold() == artist.casefold()
            and (not recording or not db.recording_id(track.id))], False


def local_picks(db, limit=8):
    """Return small shelves of available local recordings without stream lookups."""
    limit = max(1, min(limit, 24))
    songs = "SELECT id,title,artist FROM tracks WHERE missing=0 AND server_id=''"
    favorites = db.query(songs + """ AND favorite=1 AND last_played<? ORDER BY last_played,id LIMIT ?""",
                         (int(time()) - 30*86400, limit))
    albums = db.query("""SELECT min(t.id), t.album, coalesce(nullif(t.album_artist,''),t.artist)
        FROM tracks t WHERE missing=0 AND server_id='' AND album<>''
        GROUP BY t.album, coalesce(nullif(t.album_artist,''),t.artist)
        HAVING max(t.plays)=0 ORDER BY max(t.added) DESC, min(t.id) LIMIT ?""", (limit,))
    newest = db.query(songs + " ORDER BY added DESC,id DESC LIMIT ?", (limit,))
    return [("Forgotten favorites", favorites), ("Unplayed albums", albums), ("Recently added", newest)]


def evidence(track, proposed):
    differences = []
    for field in ("title", "artist", "album", "album_artist", "year"):
        old, new = getattr(track, field), proposed.get(field)
        if old and new and str(old).casefold() != str(new).casefold():
            differences.append(field.replace("_", " "))
    duration = proposed.get("duration")
    if duration and track.duration and abs(track.duration-duration) > 2000:
        differences.append("duration")
    return differences
