# Stoctave 0.13.1

This patch focuses on the pause when you move a saved station, a queue entry or a playlist track.

- **Saved radio** keeps the table and selection in place. Once stations have an order, moving one station up or down within the same group normally writes just two positions. Crossing the favorites boundary still pins or unpins it.
- **Queue** updates changed rows on the same page. The player groups rapid edits into a single session save over a short interval and flushes pending changes when you quit. Drag near an edge to scroll.
- **Playlist editor** keeps undo and redo for selected occurrences, including repeated songs. Use Alt+Up or Alt+Down to move your selection. Large playlists can save in the background.
- **Convert audio** checks file names in the background after you pause typing. The preview shows up to 50 paths. All files are checked again before conversion and existing files remain protected.

See [timings and test limits](https://github.com/thgzzs/stoctave-player/blob/v0.13.1/docs/verification-0.13.1.md) for the comparison with 0.13.0.

## Installation

- **Windows x64** — From Stoctave 0.7.1 or later use **Settings → About**. For a fresh installation extract the ZIP or 7z and open `Stoctave/Stoctave.exe`. Older versions need the [manual upgrade](https://github.com/thgzzs/stoctave-player/blob/v0.13.1/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.13.1_all.deb`. The wheel and source distribution require system GStreamer and PyGObject.
- Verify downloads against `SHA256SUMS`. Back up the library before upgrading. Existing catalog and profile paths are unchanged.
