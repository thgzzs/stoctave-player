# Stoctave 0.14.1

This hotfix makes collection controls easier to find and fixes hard-to-read text in metadata previews and folder browsing.

- Sort directly on collection pages. Use the button beside Albums or Artists to switch between list and artwork views. The main search field replaces the collection filter popup.
- **Settings → Appearance → Artwork size** applies to both Albums and Artists. New profiles start at Large. If you previously chose different sizes, the Artists setting takes precedence. Artist pictures are circular again, and **Show artist banners** is in Appearance.
- Choose **More actions → Search Wikimedia Commons…** on an artist page to review a search, preview a photo and check its credit and license. Only Apply replaces the existing photo. Offline mode blocks the lookup.
- Find **Library health** in **Settings → Library**. Streamed songs now group compact actions beside Online lookup.
- Returning to the bottom of an artwork grid preserves your place as the covers resize.

## Installation

- **Windows x64** — Update from **Settings → About** or extract the ZIP or 7z and open `Stoctave/Stoctave.exe`. For versions before 0.7.1, follow the [manual upgrade guide](https://github.com/thgzzs/stoctave-player/blob/v0.14.1/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.14.1_all.deb`. The wheel and source distribution require system GStreamer and PyGObject.

Back up your library before upgrading and verify your download against `SHA256SUMS`.
