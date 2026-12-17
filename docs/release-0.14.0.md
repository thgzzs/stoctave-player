# Stoctave 0.14.0

Home now puts a paused recording within reach. While you listen, the resume card steps aside. Use **Customize Home** beside the title to move, hide or reset shelves.

- **Library** remembers how you browse each collection. Change artwork size, switch between grid and list, filter a view or sort by play count. Back returns to your place. A compact icon rail leaves more room for music.
- **Discover** suggests albums, forgotten favorites, genres and stations before you search. Local picks work offline. Provider searches keep their last few terms in memory for the session. Retry restores the original query after a temporary failure.
- **Albums, artists and playlists** share Play, Shuffle, Favorite, More and Pin actions. Favoriting a collection leaves individual track ratings and favorites alone. Choose artist photos and release order from More. Single labels use explicit release tags on newly indexed or changed files.
- **Song details** offer full-screen lyrics and expandable credits and file information. The Playing panel separates source format, processing and the format negotiated at the GStreamer sink. Physical device output can differ.

See the [screenshots, performance comparison and verification notes](https://github.com/thgzzs/stoctave-player/blob/v0.14.0/docs/verification-0.14.0.md).

## Installation

- **Windows x64** — From Stoctave 0.7.1 or later use **Settings → About**. For a fresh installation extract the ZIP or 7z and open `Stoctave/Stoctave.exe`. Older versions need the [manual upgrade](https://github.com/thgzzs/stoctave-player/blob/v0.14.0/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.14.0_all.deb`. The wheel and source distribution require system GStreamer and PyGObject.
- Verify downloads against `SHA256SUMS`. Back up the library before upgrading. Existing catalog and profile paths are unchanged.
