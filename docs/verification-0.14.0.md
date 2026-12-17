# Desktop verification for Stoctave 0.14.0

[Issue #19](https://github.com/thgzzs/stoctave-player/issues/19) covers Home, Library, Discover, detail pages and responsive playback. The optional P3 work on detachable panels and deeper layout customization remains separate.

## Visual comparison

The captures use generated FLAC files and the software sink in `tools/capture.py`. Select an image to inspect the full resolution.

| Layout | 0.13.1 | 0.14.0 |
| --- | --- | --- |
| Desktop, 1440 × 900 | ![Earlier desktop](https://raw.githubusercontent.com/thgzzs/stoctave-player/v0.13.1/docs/stoctave-library.webp) | ![Listening shelves and inspector](stoctave-library.webp) |
| Compact, 900 × 650 | ![Earlier compact view](https://raw.githubusercontent.com/thgzzs/stoctave-player/v0.13.1/docs/stoctave-compact.webp) | ![Songs with two-row transport](stoctave-compact.webp) |
| Portrait, 480 × 840 | ![Earlier portrait view](https://raw.githubusercontent.com/thgzzs/stoctave-player/v0.13.1/docs/stoctave-portrait.webp) | ![Albums with compact navigation](stoctave-portrait.webp) |

[First launch](stoctave-first-launch.webp) · [Artist and icon rail](stoctave-rail.webp) · [Discover](stoctave-explore.webp) · [Song](stoctave-track.webp) · [Album and queue](stoctave-album-queue.webp) · [Playlist](stoctave-playlist.webp) · [Light theme](stoctave-light.webp)

## Checks

- The layout tests exercise 480, 720, 900, 1440 and 1920 logical pixels with Qt scaling at 100%, 125%, 150% and 200%. Separate tests cover a short 380 px window, 85% and 155% app text, Portuguese navigation, visible focus and controls with accessible names.
- Library checks cover first use, filter and sort preferences, restoring table position, multi-disc numbering, an explicitly tagged single, a compilation appearance, album cover fallbacks, incomplete tags, playlist order, pins and a paused recording. Artist photos stay local to the profile. Previously indexed files without release-type data stay in Albums until their tags are read again.
- Discovery tests exercise an offline profile, a local album, switching sources during a request, a temporary error, a successful retry with zero results and a credentials error. Provider responses in these tests are simulated. Local music stays available during an outage.
- Playback tests cover keyboard actions, context menus, queue ordering, output changes, signal format reporting, timed lyrics, mini player and Focus. Contrast checks use Qt palette values. Accessible names are checked through Qt. Hardware audio output and a listening session with a screen reader are outside these automated checks.

## Large collection

Run `tools/desktop_benchmark.py` under Linux with Qt offscreen and the selected checkout's `src` on `PYTHONPATH`. Each fresh profile contains 100,000 synthetic catalog rows, with no artwork or network activity. The benchmark scrolls Songs and resizes the window through navigation breakpoints. Each entry below is the median of 60 event processing steps after ten warmups. Resident memory is measured after both operations. Run order was 0.13.1, 0.14.0, 0.14.0, 0.13.1.

| Measurement | 0.13.1 runs | 0.14.0 runs |
| --- | --- | --- |
| Scroll, ms | 5.73, 6.12 | 5.57, 5.79 |
| Resize, ms | 12.39, 14.31 | 13.91, 12.09 |
| Resident memory, MiB | 98.9, 98.8 | 98.7, 98.0 |

The paired runs show similar memory use and overlapping resize times. These are software-rendered development measurements. They do not measure physical display refresh, live provider latency or the cost of decoding cover images. The [earlier benchmarks](benchmarks.md) cover different workloads.
