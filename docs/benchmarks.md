# Performance and audio verification

## Stoctave 0.14.0

[Release notes and installation](release-0.14.0.md) · [Desktop comparison and large collection measurements](verification-0.14.0.md)

## Stoctave 0.12.0

[See the matched runs, search variability, session timings, layout matrix, clipping counts and delayed stream captures](verification-0.12.0.md).

## Queue and audio measurements for 0.11.0

The comparison uses 0.10.0 at `779f2fb` and the 0.11.0 implementation at `41abf2b`. Both ran on the same AMD EPYC 9V74 virtual machine, ext4, Debian 13, Python 3.13.5, PySide6 6.12.1 offscreen and GStreamer 1.26.2. Results describe software sinks and generated media. OS caches remained warm. No physical endpoint, cold boot, wide-area service or personal 100,000-recording library was measured.

### Startup and search

Run `tools/online_benchmark.py` with the same After the Rain FLAC and `--rows 100000`. Alternate builds in four pairs, reversing order on each pair. Each process starts with an empty profile, samples idle memory eight times, plays five local and five loopback trials and searches 31 distinct terms in a synthetic catalog. Cells show the median and range across four process results.

| Measurement | 0.10.0 | 0.11.0 |
| --- | ---: | ---: |
| Offline first paint, ms | 256.57 (246.04–340.22) | 254.40 (237.58–260.26) |
| Idle RSS, MiB | 92.22 (92.13–92.24) | 92.32 (92.30–92.34) |
| Local first buffer, ms | 4.93 (4.84–5.01) | 4.90 (4.77–4.93) |
| Loopback HTTP first buffer, ms | 5.17 (5.06–5.25) | 5.16 (5.03–7.01) |
| Indexed search p50, ms | 0.665 (0.66–0.68) | 0.695 (0.66–0.71) |
| Indexed search p95, ms | 0.76 (0.73–0.99) | 1.03 (0.94–1.13) |
| Table redraw p50, ms | 22.77 (21.97–23.86) | 22.61 (22.19–23.58) |
| Table redraw p95, ms | 42.04 (40.98–47.14) | 41.52 (39.05–42.23) |

Search tail latency rose. The new recommendation shelves run on request in a worker. Calling `matching.local_picks` seven times on the same synthetic layout took 104.81–107.10 ms. The album query still groups the catalog. Each shelf returns eight entries by default, with a hard limit of 24.

A separate run of `tools/library_benchmark.py` used 500 alternating copies of the first two six-second FLAC fixtures described below, 100,000 synthetic search rows and 25 seconds of playback per build. Import went from 544.8 to 618.1 files/s, unchanged rescan from 31,192 to 41,808 files/s. Five idle seconds used 55.1 vs 41.8 ms of CPU and median RSS of 112.4 vs 112.6 MiB. Playback took 1.02 vs 1.27 CPU seconds at a median 117.6 MiB on both builds. Treat these single trials as observations, especially the 12–16 ms rescans.

### Queue cost and sustained playback

Use `tools/queue_benchmark.py` against each source tree via PYTHONPATH. One warm-up and 200 measured Next / Back / Play next sequences per size, 21 SQLite session writes. The table shows median / p95 for 100,000 upcoming IDs with shuffle off. The list implementation remains in place. Full session serialization dominates, so position-only saves stay separate.

| Operation | 0.10.0 | 0.11.0 |
| --- | ---: | ---: |
| Next, µs | 9.94 / 22.67 | 10.03 / 23.55 |
| Back, µs | 14.16 / 15.44 | 10.01 / 14.46 |
| Play next, µs | 22.40 / 23.80 | 10.14 / 15.54 |
| Save, ms | 16.56 / 17.63 | 16.31 / 20.71 |

Previous retains the most recent 256 positions, including after saving, reopening and importing a longer legacy session. This limit is independent of listening events, play counts and uploads. New shuffled sessions retain a rank per occurrence. Legacy sessions can only reconstruct ranks from their stored cycle. The regression suite checks all 256 four-position sequences and a 10,000-advance repeat loop.

Run `tools/session_benchmark.py MUSIC --queue 100000 --seconds 300` once per build. Generate 24 album folders, each with one six-second mono FLAC at 48 kHz and a distinct solid-color 600 × 600 cover.png. For index i from 0 to 23 use a sine at 220 + 10i Hz, cover hue 15i, artist Band (i mod 4), album Disc ii and title Cut ii. The 1280 × 800 window scrolls the album grid twice, 20 viewport grabs each. Cold means the player artwork cache was cleared. The event loop includes a 10 ms sleep. A clocked fakesink measures handoff delay beyond the previous buffer duration.

| One five-minute run | 0.10.0 | 0.11.0 |
| --- | ---: | ---: |
| Cold grid p50 / p95, ms | 1.91 / 6.73 | 1.85 / 7.14 |
| Warm grid p50 / p95, ms | 1.74 / 2.35 | 1.89 / 2.48 |
| First observed output including queue setup, ms | 69.80 | 71.99 |
| Event loop p50 / p95 / max, ms | 10.11 / 10.86 / 103.76 | 10.11 / 10.95 / 108.23 |
| RSS start / peak / end, MiB | 114.53 / 126.57 / 126.57 | 113.58 / 125.81 / 125.81 |
| Process CPU seconds | 11.38 | 11.35 |
| Track changes / background scans requested / peak deferred imports | 49 / 5 / 0 | 49 / 5 / 0 |
| Output gaps over 50 ms | 0 | 0 |

Both ended with 5,378,016 bytes in the art cache. The candidate grew by 12.23 MiB. A single run cannot establish long-term stability. The longest UI interval exceeded 100 ms on both versions.

### Sample continuity and recovery

Run `tools/transition_check.py` with localhost excluded from proxies. The clocked S16LE appsink captured the exact deterministic mono PCM in each pair, with zero missing or repeated samples. Inputs are two half-second WAV sections. The CUE case uses adjacent ranges in one file. The HTTP fixture exercises a local Subsonic ping, stream URL creation and HTTP playback. The second server item reuses the probe. No buffering polls fired. Short transient states between polls are possible.

| Transition | Frames | Boundary delay, ms | Server resolution, ms | First buffer after load, ms |
| --- | ---: | ---: | ---: | ---: |
| CUE range → next range | 48,000 | 6.59 | — | 14.28 / 0.97 |
| Server → server | 48,000 | 10.83 | 4.312 / 0.140 | 20.63 / 5.65 |
| Local → server | 48,000 | 11.41 | 2.057 | 5.56 / 5.51 |
| Server → local | 48,000 | 9.92 | 1.701 | 4.43 / 4.61 |
| 48 → 44.1 kHz | 46,050 | 11.76 | — | 3.94 / 5.45 |

These wall-clock gaps preclude a claim of seamless remote transitions. Separate tests cover the local FLAC → WAV handoff, rejected credentials, unavailable tracks, stale responses, missing files and manual local-copy recovery. The loopback timing run contains no simulated outage.

### Gain and clipping

Run `tools/headroom.py`. The input is one second of 947 Hz, 98% full scale, 48 kHz mono, 48,000 samples. Track gain +3 dB with peak 0.98 and album gain −2 dB with peak 0.99 use the player's fallback gain calculation. Count samples at either signed 16-bit rail after output conversion. The test boosts one EQ band near the tone.

| ReplayGain | Preamp / EQ, dB | Absolute peak | Rail samples |
| --- | ---: | ---: | ---: |
| Off | 0 / 0 | 32,112 | 0 |
| Track | +6 / 0 | 32,754 | 0 |
| Track | +6 / +6 | 32,768 | 31,941 |
| Album | +6 / +6 | 32,768 | 31,750 |
| Track | −9 / +6 | 22,714 | 0 |
| Album | −9 / +6 | 18,035 | 0 |

The flat reference was sample-identical. ReplayGain peak protection alone cannot account for later EQ boosts. Attenuation now precedes EQ and the controls warn about boosts. Start flat, prefer cuts and leave more headroom than the combined boost. The −9 dB example worked for this tone only. No limiter or always-on processing was added. Physical output and bit-perfect playback remain unverified.

## Library browsing in 0.9.0

Median elapsed time per SQLite catalog call on a warm synthetic library. These timings exclude image decoding, layout, screen painting and playback.

| Request | 0.8.0 | 0.9.0 |
| --- | ---: | ---: |
| First 24 albums sorted by title | 75.13 ms | 56.36 ms |
| First 25 artist groups | 145.33 ms | 100.27 ms |
| Six newest albums for Home | 85.20 ms | 65.95 ms |

Both builds queried one disposable catalog on the same Debian 13 host with Python 3.13.5. The baseline was `b2d1ba3`. Seed 100,000 tracks numbered from zero, group every ten into one album and cycle the album artist credit through 700 names in the track artist field. Leave the album artist and artwork fields empty. Each track has one artist. Large collaborations and cold storage can change the result.

For each request, compare one untimed result from each build and then alternate the order of the two builds across 11 timed pairs using `time.perf_counter()`. Use `albums(limit=24, sort="title")`, `groups("artist", 25)` and `albums(limit=6)` on the catalog. Pass `with_art=True` for the 0.9.0 artist grid and compare names and counts. The newer query also resolves a representative artwork key where available. Both builds returned the same albums and artist counts.

## Folder monitoring in the 0.8.0 development build

On a small unchanged collection the polling build completed three timer scans per capture. The event prototype completed zero. These are single ten-minute runs per condition, with 600 one-second intervals and no dropped samples. The table shows whole-process deltas, including catalog activity and trace writes.

| Ten-minute total | Polling idle | Polling playing | Events idle | Events playing |
| --- | ---: | ---: | ---: | ---: |
| Read operations | 346 | 36,405 | 10 | 36,103 |
| Write operations | 1,097 | 59,504 | 35 | 58,494 |
| Logical bytes read | 1,097,392 | 71,761,056 | 36,964 | 70,604,829 |
| Logical bytes written | 24,347 | 4,094,845 | 17,012 | 4,095,903 |
| Storage bytes read | 0 | 0 | 0 | 0 |
| Storage bytes written | 1,163,264 | 19,955,712 | 73,728 | 19,013,632 |
| Process CPU seconds | 1.13 | 25.83 | 0.92 | 24.95 |

The busiest one-second polling scan windows reached 5% of one core idle and 9% during playback. Peak logical read/write rates were 353,482/2,445 bytes per second idle and 568,885/11,239 playing. The event runs had no scan windows. Metadata tracing was unavailable in this sandbox. Zero storage reads reflect the warm cache. These measurements cannot establish power savings.

The host ran Debian 13 x86-64 on an AMD EPYC 9V74 with virtual ext4 storage, Python 3.13.5, PySide6 6.12.1 and GStreamer 1.26.2. Qt used a 1440 × 900 offscreen window. Each isolated profile indexed the same 15 generated FLACs, five covers and five lyric files across six directories. Playback repeated a 13-second stereo 96 kHz, 24-bit FLAC through a clocked software sink with default settings. A separate psutil process sampled each player after initial import. The runs overlapped on a shared host. The baseline used `d47f09f`. The event capture used a working tree based on it, before the final unavailable-root retry and catalog range refinements in `d2607bd`. No real-library or hardware comparison is implied.

Two seven-insertion runs with the refined scanner measured 398 ms (396–432) and 399 ms (382–443) from copy completion to a refreshed Songs table and viewport capture. Each insertion copied the three-track After the Rain fixture into a fresh directory. Run `QT_QPA_PLATFORM=offscreen .venv/bin/python tools/album_latency.py /path/to/fixtures` after generating the fixtures. This repeatable burst test does not randomize insertions against the old polling timer.

### Release follow-up

For each build, seven independent profiles received the same three-track folder at matching randomized offsets of 45, 75, 78, 94, 107, 134 and 139 seconds after launch. The interval from copy completion to a captured Songs viewport containing all 18 tracks was 85.94 s median (40.96–134.94 s) for `d47f09f` and 411 ms (380–425 ms) for `b2d1ba3`. The [ten-minute comparison in issue 17](https://github.com/thgzzs/stoctave-player/issues/17) uses this release build for the event columns.

A [separate 210-second metadata trace](https://github.com/thgzzs/stoctave-player/actions/runs/49122546942) compared `d47f09f` with `1623102` on Ubuntu 24.04 CI. Each of the four simultaneous processes used its own profile and the same 15 generated tracks. Playback repeated a FLAC with a clocked software sink. Counts include opens during playback.

| Traced calls | Polling idle | Polling playing | Events idle | Events playing |
| --- | ---: | ---: | ---: | ---: |
| Timer scans | 1 | 1 | 0 | 0 |
| Music directory reads (`getdents64`) | 12 | 12 | 0 | 0 |
| Music metadata (`newfstatat`) | 23 | 39 | 0 | 16 |
| Music opens (`openat`) | 6 | 70 | 0 | 64 |
| Catalog and sidecar opens and metadata | 120 | 1,490 | 10 | 1,380 |

The workflow runs [the same trace harness](../tools/scan_metadata.py) on both builds after initial import. Average process reads from storage were zero in every condition. Average storage writes in table order were 1.97, 32.06, 0.27 and 30.51 KiB/s according to pidstat. These short windows exclude the 30-minute reconciliation pass. Windows metadata, physical disks and network shares need their own measurements.

## Folder scan protocol

Use the [instrumented polling revision](https://github.com/thgzzs/stoctave-player/commit/d47f09faaa4c94bb643f0e0b8dd317ddb4c63c5d) and the candidate on the same machine with separate copies of one profile. Use the candidate’s sampler for both. Keep the trace, profile and output outside the music folders. Install psutil on the measurement host only. Run the following from a source environment, using fresh output names for each run.

```sh
.venv/bin/pip install psutil
export STOCTAVE_SCAN_TRACE="$PWD/idle.trace"
.venv/bin/stoctave --data-dir /path/to/isolated-profile &
player=$!
# After startup indexing finishes, supply the actual workload values.
.venv/bin/python tools/scan_benchmark.py "$player" "$STOCTAVE_SCAN_TRACE" idle.jsonl \
  --revision "$(git rev-parse HEAD)" --storage NVMe --cache warm \
  --files 15000 --folders 1100 --playback idle --baseline
```

Remove `--baseline` on the event build. Repeat with one local lossless track on repeat, recording format, DSP, volume, sink, and visual settings in `--playback`. On Windows, set the trace environment variable before launch and use the child Python PID shown in the trace. Confirm that the PID matches the player in Task Manager. The sampler checks trace membership. Each 600-second capture has an initial reading and 600 scheduled intervals. Record skipped samples. Repeat a polling capture if it lacks three completed, successful timer passes.

Each JSONL file contains metadata, monotonic sample times, cumulative process counters, scan markers and a summary. Divide deltas by the actual elapsed time. CPU is user plus system seconds. A rate of 1.0 occupies one logical core. Rates for intervals overlapping scans include other activity in that second. Linux `read_chars` and `write_chars` are logical bytes, separate from storage-layer `read_bytes` and `write_bytes`. Windows read, write and other operations and bytes describe process I/O. No process counter establishes a physical drive wakeup.

Collect metadata traces separately. On Linux, use `pidstat -d -p PID 1` for storage and `strace -f -yy -e trace=getdents64,newfstatat,statx,openat -p PID` for directory and metadata calls. On Windows, map the typeperf process instance to the PID and filter Process Monitor by PID, library paths and QueryDirectory, CreateFile and metadata operations. Count database and WAL access separately. Keep raw traces private since they contain paths.

For latency, copy an album into a fresh folder each trial. Measure from copy completion until all new tracks appear in Songs. Report median and range separately for each build. Randomize insertion relative to the polling timer. The 90-second polling midpoint is a theoretical expectation only.


## Earlier development host measurements

Measurements were taken on Debian 13 x86-64 with an AMD EPYC 9V74 host, Python 3.13.5, PySide6 6.10.3, and GStreamer 1.26.2. Qt used its offscreen platform. The measurements reflect a development sandbox and warm OS file caches.

| Workload | Observed |
| --- | ---: |
| Fresh Python process to first drawn Qt window, median of 7 launches | 233 ms |
| Empty-library desktop resident memory after initial draw, median of 7 launches | 82.7 MiB |
| Indexed exact substring search of 100,000 synthetic rows, median of 31 queries | 0.49 ms |
| Indexed search at the 95th percentile | 0.86 ms |
| Headless Stoctave engine, 13-second 96 kHz, 24-bit, stereo FLAC, clocked GStreamer null sink | 32.1 MiB peak and median of the second half, 13.18 seconds observed |

Reproduce with `tools/fixtures.py` and `tools/benchmark.py` from a working Stoctave environment:

```sh
.venv/bin/pip install Pillow
.venv/bin/python tools/fixtures.py /tmp/sonora-fixtures
QT_QPA_PLATFORM=offscreen .venv/bin/python tools/benchmark.py \
  --audio "/tmp/sonora-fixtures/After the Rain/01 Silver Distance.flac"
```

The test suite compared decoded PCM with the known reference bytes at a GStreamer software sink. A second test transferred two consecutive copies using the gapless pipeline and verified both complete PCM sequences. Qt workflow tests checked enrollment of two local tracks, search, transport activation with Enter, queue, favorites, playlist persistence, position seeking, and restart with paused session restore. The spectrum test also checked that actual audio produced 32 measured bands. A separate check routed playback successively to two named ALSA null PCMs using the device-selection adapter. The device discovery interface used test entries for that check. These checks cover the software path. Physical devices, exclusive mode, audible transitions, graphics frame rate, and true cold-boot startup were unavailable in the sandbox.

## Explore and playback visuals in 0.6.0

On the same Linux development session, 16 alternating first-paint runs per revision measured 201.3 ms median on main (`2bb0b08`) and 200.4 ms on the Explore candidate. Median initial RSS was 87.8 and 88.0 MiB respectively. The app opened its empty local library with Qt offscreen in fresh processes and warm OS file caches.

For spectrum redraws, play the same long FLAC through a clocked software sink with Stoctave's Playing inspector visible, both spectrum displays enabled, and waveform analysis disabled. Across two 14-second samples each, process CPU time was 314–331 ms on main, 460–500 ms with interpolated spectra at Qt's full animation cadence, and 371–381 ms with the shipped redraw limit. Playback advanced about 14 seconds in all six runs. These samples measure the software renderer and do not establish Windows GPU or battery behavior.

## Audacious comparison

With both players set to an ALSA null PCM and reading the same FLAC, the median of three headless runs was 0.19 s wall time, 201 ms combined process CPU time, and 31.7 MiB peak RSS for the Stoctave/GStreamer harness. Audacious 4.4.2 was 0.03 s wall time, 29.3 ms CPU time, and 16.8 MiB peak RSS. The null PCM consumes data without a physical audio clock. This measurement is useful for the cost of process startup and uncapped decoding and does not measure normal playback efficiency or an equivalent desktop experience.

To reproduce, configure Audacious to use ALSA output, point `ALSA_CONFIG_PATH` to a temporary ALSA config with `pcm.!default { type null }`, install the GStreamer ALSA plug-in, and add `--audio-only --alsa --audacious /usr/bin/audacious` to the benchmark command.

## Roadmap comparison

The baseline was main at `4e792d1`. Both runs used the same Debian 13 x86-64 sandbox, AMD EPYC 9V45, Python 3.13.5, PySide6 6.12.1, GStreamer 1.26.2, offscreen Qt and warm OS file caches. The library workload used 100,000 synthetic rows, 1,000 physical copies of the same FLAC fixture for import, and a clocked software sink for playback. Startup was measured separately with seven fresh processes per build. Rescan used the unchanged imported files.

| Workload | Main | Roadmap branch |
| --- | ---: | ---: |
| Startup to first Qt paint, median | 181.6 ms | 183.4 ms |
| Initial desktop RSS, median | 82.1 MiB | 82.8 MiB |
| Indexed search at 100,000 rows, p50 / p95 | 0.54 / 0.77 ms | 0.39 / 0.55 ms |
| Viewport redraw at 100,000 rows, p50 / p95 | 8.21 / 11.99 ms | 7.88 / 11.02 ms |
| Import of 1,000 FLAC files | 1.303 s | 1.309 s |
| Rescan of the 1,000 unchanged files | 14 ms | 15 ms |
| Five-second idle, CPU time / median RSS | 20.5 ms / 110.0 MiB | 34.2 ms / 110.9 MiB |
| 32-second clocked playback, CPU time / median RSS | 1,789.3 ms / 116.7 MiB | 1,804.6 ms / 117.4 MiB |
| Track restarts observed during clocked playback | 2 | 2 |

Startup initially measured 196.5 ms on the feature branch. Profiling showed repeated SQLite commits during initialization. Grouping schema, index and search table changes into transactions brought the median to 183.4 ms. The other workload rows are from the paired run before that final startup change. The separate startup harness measured indexed search p95 at 0.64 ms on main and 0.73 ms on the final branch, so the samples demonstrate sub-millisecond indexed queries with run-to-run variation. The playback and idle samples show small increases in CPU time and RSS on the roadmap branch.

Run the same harness with either checkout's `src` on `PYTHONPATH` and the same installed dependencies and fixture. The storage path and software renderer affect timing. Use a native desktop session, real varied media, longer playback and a true cold launch for production-facing comparisons.

```sh
QT_QPA_PLATFORM=offscreen PYTHONPATH="$checkout/src" .venv/bin/python tools/benchmark.py --rows 100000
QT_QPA_PLATFORM=offscreen PYTHONPATH="$checkout/src" .venv/bin/python tools/library_benchmark.py \
  "/tmp/sonora-fixtures/After the Rain/01 Silver Distance.flac" --rows 100000 --files 1000 --play-seconds 32
```

## Mixed-format continuation

The before revision was the draft at `42725a0`. The same AMD EPYC 9V45 sandbox ran Debian 13, Python 3.13.5, PySide6 6.12.1 and GStreamer 1.26.2. The harness used 100,000 generated catalog rows and imported 1,000 files copied from seven recordings in six formats. Each playback run looped the seven originals for 180 seconds through a clocked software sink with Qt offscreen. The startup harness sampled fresh processes on a warm cache. Each startup value below is the range of two seven-launch medians.

| Workload | Before | After |
| --- | ---: | ---: |
| Startup to first paint | 232.6–247.8 ms | 177.1–206.3 ms |
| Initial desktop RSS | 82.8 MiB | 83.7 MiB |
| Indexed search at 100,000 rows, p50 / p95 | 0.42 / 0.62 ms | 0.38 / 0.58 ms |
| Viewport redraw at 100,000 rows, p50 / p95 | 7.89 / 10.91 ms | 7.63 / 10.45 ms |
| Import of 1,000 mixed-format files | 1.608 s | 1.585 s |
| Unchanged-file rescan | 18 ms | 16 ms |
| Five-second idle, CPU time / median RSS | 145.9 ms / 113.7 MiB | 37.5 ms / 114.4 MiB |
| 180-second playback, CPU time / median RSS | 11,467.7 ms / 124.1 MiB | 11,142.3 ms / 124.2 MiB |
| Track changes | 20 | 20 |
| Longest observed wait for UI position or track change | 69 ms | 110 ms |

A second candidate sample measured redraw p95 at 11.70 ms. Startup and five-second idle also varied across runs. The measurements do not establish a sustained speedup. RSS rose slightly, and both runs completed the same number of track changes. The reported wait is sampled UI progress and does not measure silent samples or audio underruns. Native cold startup and a real collection with at least 100,000 tracks and artwork remain unmeasured.

Pass each recording after the first with `--also`. For example, use two FLAC recordings from `tools/fixtures.py` and one each of MP3 (44.1 kHz VBR), Opus (48 kHz), AAC/M4A (48 kHz), Vorbis (44.1 kHz) and AIFF (96 kHz 24-bit).

```sh
QT_QPA_PLATFORM=offscreen PYTHONPATH="$checkout/src" .venv/bin/python tools/library_benchmark.py \
  first.flac --also second.flac --also clip.mp3 --also clip.opus --also clip.m4a \
  --also clip.ogg --also clip.aiff --rows 100000 --files 1000 --play-seconds 180
```

## Encoder delay and padding

The decoder check generates a 23,457-frame, 48 kHz mono reference with an audible marker at each end. It measures decoded PCM at the software sink. The MP3 cases use the same Xing delay/padding fields with the original FFmpeg identifier and with a LAME identifier substituted in the test fixture. The Opus handoff also checks exact bytes for the following WAV.

| Fixture | Linux GStreamer 1.26.2 | Packaged Windows GStreamer 1.28.9 |
| --- | --- | --- |
| VBR MP3, LAME identifier | 23,457 frames, both markers aligned | 23,457 frames, both markers aligned |
| VBR MP3, FFmpeg identifier | 25,344 frames, leading marker at frame 1,146 | 25,344 frames, leading marker at frame 1,146 |
| AAC in M4A | 22,528 frames, opening marker missing | 23,458 frames, both markers aligned |
| Opus | 23,457 frames, both markers aligned | 23,457 frames, both markers aligned |

The packaged Windows command runs against the bundled plug-ins. Codec expectations apply to these fixtures and backends. Gapless CUE wall-clock timing, additional encoder variants, and physical-output continuity require separate measurements.

## Play/pause response

On Debian 13 with offscreen Qt and a clocked GStreamer software sink, the harness sampled 80 alternating pause/resume calls in each run. The previous draft at `7fac9c0` returned in 0.80–0.92 ms median and 4.01–4.13 ms p95. The updated handler returned in 0.24–0.28 ms median and 0.47–0.58 ms p95. It leaves layout, artwork and waveform state in place and uses the existing autosave timer. These timings measure the handler through return, with the same media and settings on both revisions. Physical Windows output latency and audible stutter require endpoint tests.

```sh
QT_QPA_PLATFORM=offscreen PYTHONPATH="$checkout/src" .venv/bin/python tools/transport_benchmark.py \
  "/tmp/sonora-fixtures/After the Rain/01 Silver Distance.flac"
```

## Responsive transport and packaging audit

The responsive regression test checks the original transport order in wide mode, the position of each control from 455 to 1,760 logical pixels, and Settings at 85%, 100%, and 155% text size. It uses the offscreen Qt renderer. Physical DPI changes and Windows taskbar hover are separate checks.

The paired audit used the same Debian development host, Qt offscreen and GStreamer software sink for the preceding revision (`df2a517`) and the new responsive layout. Startup consists of two seven-launch medians with reversed run order. The library workload used 100,000 synthetic catalog rows, 1,000 copies of six local recordings spanning six formats, and 45 seconds of playback.

| Workload | Before | After |
| --- | ---: | ---: |
| Startup to first paint, range of two medians | 188.9–223.2 ms | 204.7–243.9 ms |
| Initial desktop RSS | 84.0 MiB | 84.0 MiB |
| Search p95 in the library workload | 0.66 ms | 0.50 ms |
| Viewport redraw p95 | 10.80 ms | 10.81 ms |
| Import / rescan | 1.600 s / 16 ms | 1.589 s / 16 ms |
| Five-second idle CPU / RSS | 32.6 ms / 112.3 MiB | 32.3 ms / 112.4 MiB |
| 45-second playback CPU / RSS | 4,172.6 ms / 120.0 MiB | 3,363.4 ms / 120.4 MiB |
| Track changes | 5 | 5 |

The candidate started more slowly in both sampled pairs, while steady redraw timing and memory stayed close. The single playback sample does not establish a general CPU improvement. Reproduce with the same `tools/benchmark.py` and `tools/library_benchmark.py` commands above, six fixtures, and `--play-seconds 45`.

For Windows package comparisons, the previous portable payload was 293.5 MiB extracted, 116.4 MiB ZIP, and 73.0 MiB solid 7z. The Windows job records the same numbers for the audio-only build and compares the available FFmpeg audio decoder factories to the full MSYS2 reference. File fixtures also test playback through the staged `Stoctave.exe`, including audio from a video-containing MP4. The resulting codec and archive measurements are available in the [Windows workflow](https://github.com/thgzzs/stoctave-player/actions/workflows/windows.yml) logs and size report.

## Seek line, queue and folder preview

On the same Debian host, compare the previous draft (`7ce20f7`) with the seek, shutdown, queue, and relink revision. Use the existing `tools/benchmark.py` for seven startup runs and `tools/library_benchmark.py` with a FLAC carrying an embedded PNG cover, a second Opus recording, `--files 300`, and `--play-seconds 30`. The library workload uses 100,000 synthetic rows for search and scrolling, 300 copies for scanning, and a clocked software sink for playback.

| Measurement | Previous draft | This revision |
| --- | ---: | ---: |
| Startup to first paint, median | 207.6 ms | 228.4 ms |
| Initial desktop RSS, median | 84.0 MiB | 84.2 MiB |
| Warm library search p95 | 0.49 ms | 0.49 ms |
| Viewport redraw p95 | 11.48 ms | 11.12 ms |
| Import / rescan | 0.524 s / 5 ms | 0.531 s / 5 ms |
| Playback RSS, median | 114.6 MiB | 114.6 MiB |
| Track changes in 30 seconds | 5 | 5 |

Startup was slower in this seven-run pair. The other measurements were close. The benchmark separates search, scrolling, and scanning from sustained playback. It does not establish Windows endpoint behavior or how a representative real collection performs with all actions running together.

## Transport layout comparison

The centered prototype placed track identity at the left, playback controls in the upper center, audio utilities at the right, and the mirrored waveform on a second row. In Qt at 100% text size with a local FLAC loaded, the two layouts measured as follows in logical pixels.

| Window | Responsive dock height / timeline width | Centered prototype height / timeline width |
| --- | ---: | ---: |
| 455 × 710 | 110 / 194 | 104 / 303 |
| 760 × 640 | 110 / 446 | 104 / 608 |
| 1,400 × 760 | 64 / 453 | 104 / 1,248 |

The prototype gives the timeline more horizontal space. The responsive layout keeps the existing control order and uses 40 fewer vertical pixels at desktop width, so it remains the default. The shipped timeline also reveals the waveform on keyboard focus and when dragging, including with reduced motion.

## Live audio controls

On the same Debian host with GStreamer 1.26.2, an eight-second 48 kHz PCM WAV was rendered to a clocked software sink. Three launches per revision measured from each control call to the first output buffer with the changed gain or mute state. The initial implementation filled roughly one second of its audio queue after DSP. The shorter queue stage capped it at 30 ms and used 10 ms PCM buffers. The current implementation moves master volume and mute out of DSP and into the output stream. A sink without its own volume control uses playbin's fallback after the queue.

| Control | Initial DSP volume | DSP volume with shorter queue | Output volume with software sink |
| --- | ---: | ---: | ---: |
| Volume | 1,150–1,151 ms | 58–59 ms | 18–20 ms |
| Mute | 1,112–1,114 ms | 55–56 ms | 15–16 ms |
| Unmute | 1,112–1,115 ms | 54–59 ms | 14–17 ms |

The live-control regression checks audio samples while volume, mute and EQ change. The output-switch test verifies that a replacement stream receives the saved volume and mute before its first buffer. Separate checks verify 32-bit PCM at Flat EQ and continuity across a FLAC-to-WAV boundary between 10 ms blocks. Windows shared-mode WASAPI applies native gain at the output stream. The software benchmark does not measure an actual Windows audio device.

## Desktop polish

The same Debian host ran the before and after revisions with a clocked software sink, two source recordings copied to 300 local files, and 100,000 generated catalog rows. Each revision completed four track transitions in a 28-second playback sample. Exhaustive hardware checks and large real-library tests remain separate.

| Metric | Before | After |
| --- | ---: | ---: |
| Search median / p95 | 0.42 / 0.66 ms | 0.41 / 0.74 ms |
| Scroll redraw median / p95 | 10.10 / 15.39 ms | 8.06 / 11.16 ms |
| Playback median RSS | 115.2 MiB | 115.0 MiB |
| Playback process CPU time | 699 ms | 784 ms |
| Longest observed playback stall | 57 ms | 55 ms |
| Play/pause handler median across three 80-toggle runs | 0.21–0.24 ms | 0.13–0.15 ms |

With the dock analyzer enabled, the paired playback sample used an additional 85 ms of process CPU over 28 seconds. The analyzer can be disabled in Audio settings. The one sample per revision estimates cost under this workload.

## Browsing and recovery follow-up

On the same offscreen Debian host, compare 0.5.0 with the library update using 100,000 generated catalog rows, 300 copies of two FLAC and Opus fixtures, and 24 seconds of clocked software playback.

| Metric | 0.5.0 | Library update |
| --- | ---: | ---: |
| Indexed search p95 | 0.71 ms | 0.74 ms |
| Scroll redraw p95 | 14.45 ms | 14.51 ms |
| Playback median memory | 115.0 MiB | 114.9 MiB |
| Playback process CPU | 618 ms | 687 ms |
| Longest sampled gap in playback progress | 55 ms | 55 ms |

The scroll benchmark moves the scrollbar directly and measures redraw cost. The wheel test separately verifies eased mouse-wheel steps and native trackpad handling. In two eight-second hidden-window runs per revision, Stoctave stopped posting spectrum messages and continued advancing. CPU samples overlapped at 102–106 ms before and 97–129 ms after. They do not establish a CPU saving.

A five-minute, 96 kHz FLAC took 309–324 ms to decode and store as a peak envelope. Reading the same 320 peaks from the disk cache took 0.15–0.18 ms across three trials. These results cover warm-cache software runs. Native cold startup, large real collections, and external Windows drives and audio devices still need measurement.

## Offline startup with online sources available

On the same offscreen Debian host, the median first-paint time across each set of seven warm launches ranged from 186–235 ms on PR #4 and 198–214 ms with optional lookups and radio available. Reversing run order changed the direction of the timing difference. Median startup memory was 85.7 MiB before and 87.0–87.1 MiB after. A saved-radio test verifies that launching the app with a station selected does not start a connection.
## Issue 11 consolidation

Three baseline and three candidate runs were alternated on the same Linux host. Both revisions used Qt offscreen, the same GStreamer software sink, one generated FLAC, and a 100,000-track catalog. Each run measured first buffer arrival over local storage and loopback HTTP, plus 40 library scroll redraws.

| Measurement | Baseline `06ea9b0` | Consolidation |
| --- | ---: | ---: |
| Debian archive | 289,856 bytes | 298,672 bytes |
| Offline first paint, median | 177.5 ms | 179.6 ms |
| Idle memory, median | 91.55 MiB | 91.61 MiB |
| Local first audio buffer, median | 4.61 ms | 2.57 ms |
| Loopback HTTP first audio buffer, median | 4.80 ms | 4.72 ms |
| 100,000-track scroll redraw p95, median across runs | 24.70 ms | 25.05 ms |
| Indexed search p95, median across runs | 0.80 ms | 0.98 ms |

Candidate startup varied from 178 to 790 ms. The new integrations load on demand, and the disabled ListenBrainz path creates no worker or timer. First audio is sampled at a two-millisecond interval. These samples do not establish a timing improvement or regression. The Windows workflow runs the same workload separately from its package tests, using the packaged runtime for both revisions. Its compact artifact also contains the ZIP size report.
