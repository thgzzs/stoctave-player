# Stoctave 0.9.0

Resize the player while you listen. The library adapts to the space between the side panels, and Focus mode fits the artwork and track credits above the playback controls.

## What changed

- **Library** uses quieter surfaces, lighter row separators and clearer selection highlights. Artist tiles use artwork from your local collection. Album covers stay square, and the grid limits their size on wide screens.
- **Songs and playlists** give the title priority when columns get tight. Play, queue, filter and playlist actions wrap onto additional rows. Large text and high-density displays get appropriately sized thumbnails.
- **Focus and full screen** put the title and artist beside the artwork in shallow windows and below it in taller windows. The mini player shares the playback bar's track information.
- **Discover and settings** adapt navigation and action groups to the available width. Opening a page from a full-width queue reveals that page. Folder and backup actions stay accessible by scrolling.
- **Browsing** skips text matching for an empty album query, reuses unchanged sidebar controls and avoids redundant cover rendering during small size changes.

[See the screenshots](https://github.com/thgzzs/stoctave-player/blob/v0.9.0/README.md#screenshots) · [Catalog measurements](https://github.com/thgzzs/stoctave-player/blob/v0.9.0/docs/benchmarks.md#library-browsing-in-090) · [Open checks and roadmap](https://github.com/thgzzs/stoctave-player/issues/17)

## Installation

- **Windows x64** — Update from 0.7.1 or 0.8.0 through **Settings → About**, or extract the ZIP or 7z into a fresh folder and run `Stoctave/Stoctave.exe`. For older builds, follow the [manual upgrade instructions](https://github.com/thgzzs/stoctave-player/blob/v0.9.0/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.9.0_all.deb` from the download folder. The Python wheel and source distribution need system GStreamer and PyGObject.
- Verify downloads against `SHA256SUMS`. Existing library and profile locations are unchanged.
