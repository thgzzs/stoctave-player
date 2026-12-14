# Stoctave 0.11.0

Shuffle now restores duplicate tracks in their original order, including after restart. Play next keeps priority and repeat-all reshuffles every pass. Previous remembers the latest 256 positions without trimming listening history.

- **Settings → Library** adds offline mode, redacted connection checks and an optional radio timer. The default remains **Until skipped**.
- **Listening history sync** shows queue usage, failures, unconfirmed deliveries and discards. Review uncertain listens at the destination before retrying.
- **From your library** finds forgotten favorites, unplayed albums and recent additions. Public ListenBrainz recommendations prefer confirmed local recordings and let you review ambiguous matches.
- **Lyrics** can remember a source and timing adjustment for each track. MusicBrainz previews identify field sources and conflicts. Replacing saved IDs requires confirmation. File tag edits report partial completion.
- **Equalizer** applies attenuation before EQ and warns about clipping risk. Leave headroom for boosts.

[Network and backup guide](https://github.com/thgzzs/stoctave-player/blob/v0.11.0/docs/privacy.md) · [Measurements](https://github.com/thgzzs/stoctave-player/blob/v0.11.0/docs/benchmarks.md) · [Remaining checks](https://github.com/thgzzs/stoctave-player/issues/17)

## Installation

- **Windows x64** — From Stoctave 0.7.1 or later use **Settings → About**. For a fresh installation extract the ZIP or 7z and open `Stoctave/Stoctave.exe`. Older versions need the [manual upgrade](https://github.com/thgzzs/stoctave-player/blob/v0.11.0/docs/windows.md#upgrade-from-the-old-archive-layout).
- **Debian 13** — Run `sudo apt install ./stoctave_0.11.0_all.deb`. The wheel and source distribution require system GStreamer and PyGObject.
- Verify downloads against `SHA256SUMS`. Back up the library before upgrading. Existing catalog and profile paths are unchanged.

The [published Windows upgrade check](https://github.com/thgzzs/stoctave-player/actions/workflows/published-upgrade.yml) uses a disposable Sonora 0.7.0 profile and a local Navidrome server to test saved sign-in. Live ListenBrainz and AcoustID verification, native large-library benchmarks and physical-device tests remain open.
