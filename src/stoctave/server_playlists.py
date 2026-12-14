"""One-way snapshots for verified Navidrome playlist endpoints."""
from contextlib import closing

from .library import PLAYLIST_INSERT
from .navidrome import remote_text, server_items
from .online import LookupError

MAX_TRACKS = 1000


def check_support(client, canceled, *, writing=False):
    client.probe(canceled, extensions=writing and not client.extensions)
    if client.server_type != "navidrome":
        client.capabilities.update(getPlaylists="Unavailable", createPlaylist="Unavailable")
        raise LookupError("Playlist transfer is currently verified for Navidrome.")
    if writing and 1 not in client.extensions.get("formPost", ()):
        if client.extensions:
            client.capabilities["createPlaylist"] = "Unavailable"
        raise LookupError("This Navidrome server does not advertise form POST for playlist creation.")


def listing(client, canceled):
    check_support(client, canceled)
    result = client.request("getPlaylists", canceled)
    return server_items(result.get("playlists"), "playlist")


def playlist(client, identity, canceled):
    result = client.request("getPlaylist", canceled, id=identity).get("playlist")
    if not isinstance(result, dict):
        raise LookupError("The server did not return a playlist.")
    entries = result.get("entry", [])
    tracks = server_items(result, "entry")
    if not isinstance(entries, list) or len(entries) > MAX_TRACKS or len(entries) != len(tracks):
        raise LookupError("This playlist has unsupported entries or more than 1,000 songs.")
    return remote_text(result, "name", "Imported playlist"), tracks


def import_snapshot(catalog, client, name, rows, stopped):
    if stopped():
        return
    tracks = catalog.server_tracks(client.profile, rows)
    if len(tracks) != len(rows) or stopped():
        return
    with closing(catalog.connect()) as db, db:
        key = db.execute("INSERT INTO playlists(name) VALUES (?)", (name,)).lastrowid
        db.executemany(PLAYLIST_INSERT, (catalog.playlist_entry(key, track.id, index) for index, track in enumerate(tracks)))
        return key


def export_candidates(catalog, playlist_id, profile):
    from .portable import UNLINKED

    entries = catalog.tracks(playlist=playlist_id, limit=MAX_TRACKS + 1)
    if len(entries) > MAX_TRACKS:
        raise LookupError("Playlist transfer supports at most 1,000 entries.")
    aliases = {row[0] for row in catalog.query("SELECT id FROM portable_servers WHERE profile=?", (profile.id,))}
    scopes = aliases | {profile.id}
    return [track for track in entries if track.server_id in scopes and track.remote_id], len(entries)


def create_snapshot(client, name, ids, canceled):
    check_support(client, canceled, writing=True)
    if not ids or len(ids) > MAX_TRACKS:
        raise LookupError("Choose a playlist with 1 to 1,000 tracks from this server.")
    try:
        created = client.request("createPlaylist", canceled, form=True, name=name, songId=ids).get("playlist")
    except LookupError:
        raise LookupError("Playlist creation could not be confirmed. Check the server before trying again.") from None
    if not isinstance(created, dict) or not (identity := remote_text(created, "id")):
        raise LookupError("The server did not confirm creation. Check its playlists before trying again.")
    _, rows = playlist(client, identity, canceled)
    if [item["id"] for item in rows] != list(ids):
        raise LookupError("The server created the playlist but kept a different set or order of tracks. Review it on the server.")
    return identity
