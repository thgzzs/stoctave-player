"""Stage a library backup before replacing any live catalog data."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from .library import ART_LIMIT, AVAILABLE, Catalog, path_status


class RestoreCanceled(ValueError):
    pass


def check_cancel(stopped):
    if stopped():
        raise RestoreCanceled("Library restore canceled.")


class StagedBackup:
    def __init__(self, directory, catalog):
        self.directory = directory
        self.catalog = catalog

    def roots(self):
        return [(path, Path(path).is_absolute() and path_status(Path(path)) == AVAILABLE) for path, in
                self.catalog.query("SELECT path FROM roots ORDER BY path")]

    def map_root(self, original, replacement, stopped):
        preview = self.catalog.prepare_root_relink(original, replacement, stopped, portable=True)
        check_cancel(stopped)
        return self.catalog.apply_root_relink(preview, stopped)

    def apply(self, current, stopped):
        # Artwork names are hashes. Publishing staged art cannot replace a current cover.
        for item in self.catalog.artwork.iterdir():
            check_cancel(stopped)
            destination = current.artwork / item.name
            if not destination.exists():
                item.replace(destination)
        check_cancel(stopped)
        with closing(self.catalog.connect()) as source, closing(current.connect()) as target:
            def progress(status, _remaining, _total):
                if status != sqlite3.SQLITE_DONE:
                    check_cancel(stopped)

            source.backup(target, pages=128, progress=progress)
        return True


def stage_archive(filename, root, stopped):
    directory = TemporaryDirectory(prefix="restore-", dir=root)
    location = Path(directory.name)
    database = location / "library.sqlite3"
    artwork = location / "artwork"
    artwork.mkdir()
    try:
        with ZipFile(filename) as archive:
            with archive.open("library.sqlite3") as source, database.open("wb") as destination:
                while block := source.read(1024 * 1024):
                    check_cancel(stopped)
                    destination.write(block)
            with closing(sqlite3.connect(database)) as source:
                source.set_progress_handler(lambda: int(stopped()), 1000)
                if source.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise ValueError("The backup database is damaged.")
                names = {name for name, in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"tracks", "playlists", "playlist_tracks", "roots", "settings"} <= names:
                    raise ValueError("This file does not contain a Stoctave library.")
            for item in archive.infolist():
                check_cancel(stopped)
                if not re.fullmatch(r"artwork/[a-f0-9]{64}", item.filename):
                    continue
                name = item.filename.rsplit("/", 1)[1]
                if item.file_size > ART_LIMIT:
                    raise ValueError("The backup contains oversized artwork.")
                with archive.open(item) as stream:
                    image = stream.read(ART_LIMIT + 1)
                if sha256(image).hexdigest() != name:
                    raise ValueError("The backup contains damaged artwork.")
                (artwork / name).write_bytes(image)
        check_cancel(stopped)
        return StagedBackup(directory, Catalog(location))
    except (OSError, ValueError, KeyError, BadZipFile, sqlite3.Error) as error:
        directory.cleanup()
        check_cancel(stopped)
        raise ValueError(str(error)) from None


def save_archive(catalog, destination, stopped):
    """Commit only a complete catalog and artwork archive, on the same filesystem."""
    from os import fsync, replace
    from zipfile import ZIP_DEFLATED

    def check(*_):
        if stopped():
            raise ValueError("Library backup canceled.")

    check()
    with TemporaryDirectory(prefix=".stoctave-save-", dir=destination.parent) as folder:
        database = Path(folder) / "library.sqlite3"
        with closing(catalog.connect()) as source, closing(sqlite3.connect(database)) as copy:
            source.backup(copy, pages=256, progress=check)
        staged = Path(folder) / "backup.zip"
        with ZipFile(staged, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
            with database.open("rb") as source, archive.open("library.sqlite3", "w", force_zip64=True) as target:
                while block := source.read(1024 * 1024):
                    check()
                    target.write(block)
            for item in catalog.artwork.iterdir():
                check()
                if re.fullmatch("[0-9a-f]{64}", item.name) and item.is_file() and not item.is_symlink():
                    with item.open("rb") as source:
                        data = source.read(ART_LIMIT + 1)
                    if len(data) > ART_LIMIT or sha256(data).hexdigest() != item.name:
                        raise ValueError("Artwork changed or is damaged. Previous backup retained.")
                    archive.writestr("artwork/" + item.name, data)
        with staged.open("r+b") as stream:
            fsync(stream.fileno())
        check()
        replace(staged, destination)
    return destination


def rotate_archive(catalog, stopped):
    """Only the three reserved slots in the private application directory rotate."""
    folder = catalog.directory / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink():
        raise ValueError("Choose a regular local backup folder.")
    slots = [folder / f"stoctave-auto-{n}.zip" for n in range(1, 4)]
    target = min(slots, key=lambda path: path.stat().st_mtime_ns if path.exists() else -1)
    return save_archive(catalog, target, stopped)
