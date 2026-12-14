"""Preview and atomically apply edits to supported audio metadata."""
from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import mutagen
from mutagen.flac import FLAC
from mutagen.oggvorbis import OggVorbis

FIELDS = (
    ("title", "Title", "title"), ("artist", "Artist", "artist"), ("album", "Album", "album"),
    ("albumartist", "Album artist", "album_artist"), ("genre", "Genre", "genre"),
    ("date", "Year", "year"), ("tracknumber", "Track number", "number"), ("discnumber", "Disc number", "disc"),
)
MULTIPLE = frozenset(("artist", "albumartist", "genre"))
SUPPORTED = frozenset((".flac", ".mp3", ".m4a", ".m4b", ".mp4", ".ogg", ".oga", ".opus", ".wv"))
REPLAYGAIN_FORMATS = frozenset((".flac", ".ogg", ".oga"))
TAG_ERRORS = (OSError, ValueError, KeyError, TypeError, mutagen.MutagenError)


@dataclass(frozen=True, slots=True)
class Edit:
    location: Path
    path: Path
    fingerprint: tuple
    changes: tuple


def validate_tags(fields):
    edits = {}
    for key, value in fields.items():
        value = value.strip()
        if not value:
            continue
        if len(value) > 4096 or any(ord(character) < 32 for character in value):
            raise ValueError("Tag values must use printable text up to 4,096 characters.")
        if key == "date" and (not re.fullmatch(r"[0-9]{4}", value) or value == "0000"):
            raise ValueError("Enter the year using four digits.")
        if key in ("tracknumber", "discnumber"):
            if not re.fullmatch(r"[1-9]\d{0,3}(?:/[1-9]\d{0,3})?", value):
                raise ValueError("Track and disc numbers must be positive, optionally followed by /total.")
            parts = list(map(int, value.split("/")))
            if len(parts) == 2 and parts[0] > parts[1]:
                raise ValueError("A track or disc number cannot exceed its total.")
        values = tuple(dict.fromkeys(part.strip() for part in value.split(";") if part.strip())) if key in MULTIPLE else (value,)
        if values:
            edits[key] = values
    return edits


def fingerprint(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def load_tags(path):
    if path.suffix.lower() not in SUPPORTED:
        raise ValueError("Tag writing is unavailable for this format.")
    media = mutagen.File(path, easy=True)
    if media is None:
        raise ValueError("The audio tags could not be read.")
    if media.tags is None:
        media.add_tags()
    return media


def prepare_tags(paths, fields, stopped, progress):
    edits, errors = [], []
    seen = set()
    for index, name in enumerate(paths, 1):
        if stopped():
            break
        location = Path(name)
        try:
            path = location.resolve(strict=True)
            if path in seen:
                continue
            seen.add(path)
            if path.stat().st_nlink > 1:
                raise ValueError("File has hard links. Edit an independent copy to preserve the original links.")
            before = fingerprint(path)
            media = load_tags(path)
            if any(key.startswith("replaygain_") for key in fields) and not isinstance(media, (FLAC, OggVorbis)):
                raise ValueError("ReplayGain tag writing supports FLAC and Ogg Vorbis.")
            changes = []
            for key, after in fields.items():
                old = media.get(key, ())
                previous = tuple(str(value) for value in old)
                if previous != after:
                    media[key] = list(after)
                    changes.append((key, previous, after))
            if before != fingerprint(path):
                raise ValueError("File changed while its tags were being read.")
            if changes:
                edits.append(Edit(location, path, before, tuple(changes)))
        except TAG_ERRORS as exc:
            errors.append(f"{location.name}: {exc}")
        progress(index, len(paths))
    return edits, errors, stopped()


def apply_tags(edits, stopped, progress, *, attempted=None, undo=None):
    updated, errors = [], []
    for index, edit in enumerate(edits, 1):
        if stopped():
            break
        staged = None
        try:
            if (edit.location.resolve(strict=True) != edit.path or fingerprint(edit.path) != edit.fingerprint
                    or edit.path.stat().st_nlink > 1):
                raise ValueError("File changed after the preview. Open a new preview before saving.")
            fd, name = tempfile.mkstemp(dir=edit.path.parent, prefix=".stoctave-tags-", suffix=edit.path.suffix)
            staged = Path(name)
            os.close(fd)
            with edit.path.open("rb") as origin, staged.open("wb") as copy:
                while not stopped() and (chunk := origin.read(1_048_576)):
                    copy.write(chunk)
            if stopped():
                break
            shutil.copystat(edit.path, staged)
            media = load_tags(staged)
            for key, previous, values in edit.changes:
                if tuple(str(value) for value in media.get(key, ())) != previous:
                    raise ValueError("File changed after the preview. Open a new preview before saving.")
                if values:
                    media[key] = list(values)
                elif key in media:
                    del media[key]
            media.save()
            with staged.open("r+b") as stream:
                os.fsync(stream.fileno())
            if stopped():
                break
            if (edit.location.resolve(strict=True) != edit.path or fingerprint(edit.path) != edit.fingerprint
                    or edit.path.stat().st_nlink > 1):
                raise ValueError("File changed while the tags were being saved.")
            os.replace(staged, edit.path)
            updated.append(str(edit.location))
            if undo is not None:
                undo.append(Edit(edit.location, edit.path, fingerprint(edit.path),
                                 tuple((key, after, before) for key, before, after in edit.changes)))
        except TAG_ERRORS as exc:
            errors.append(f"{edit.location.name}: {exc}")
        finally:
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except OSError as exc:
                    errors.append(f"{edit.location.name}: could not remove temporary file: {exc}")
        if attempted is not None:
            attempted.append(edit)
        progress(index, len(edits))
    return updated, errors, stopped()
