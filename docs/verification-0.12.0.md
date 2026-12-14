# Stoctave 0.12.0 verification

The reference is [0.11.0 at eb033cd](https://github.com/thgzzs/stoctave-player/tree/eb033cd771c6ce1109bfcde7cb26e16ff6b0c6a1). The tests below used the same Debian 13 virtual machine, AMD EPYC 9V74, Python 3.13, PySide6 6.12.1 offscreen and GStreamer 1.26.2. They measure the desktop app and software sinks. Physical output remains unverified.

## Library layout

The library header is a sibling of the page body. Scrolling, switching album views and restoring a page reuse the same controls. The title row reserves space for the Albums toggle and the subtitle uses the larger measured hint. The tab grid wraps from four to two columns when necessary. The header uses logical pixels and the existing page inset.

Run [layout_audit.py](../tools/layout_audit.py) against each source tree with the same fixtures, setting QT_SCALE_FACTOR to 1, 1.5 and 2 in separate processes. The tool captures the four pages, focused hover, press, disabled choice, Discover, settings, Focus and mini player. Compare bounds.json at each scale. Resolutions below the minimum logical window are omitted.

| Physical target | App text | Theme and language | Display scales |
| --- | --- | --- | --- |
| 640 × 540 | 100% | Dark English | 100% |
| 720 × 1280 | 155% | Light Portuguese | 100%, 150% |
| 1024 × 768 | 85% | OLED English, custom green | 100%, 150%, 200% |
| 1280 × 720 | 100% | Dark Portuguese | 100%, 150% |
| 1920 × 1080 | 155% | Light English | 100%, 150%, 200% |
| 3440 × 1440 | 100% | OLED Portuguese, custom green | 100%, 150%, 200% |
| 3840 × 2160 | 85% | Dark English | 100%, 150%, 200% |

187 captures per revision. Across 68 page states, title origins and individual tab rectangles had zero logical pixel drift within each configuration. Play and seek geometry matched the reference throughout. An initial 4 px toolbar jump at 85% text came from the toolbar shrinking under content pressure. Reserving its measured height keeps the search field at 32 px on all pages in the two affected layouts. Previously Albums alone shrank it to 30 px. [Qt tests](../tests/test_library_header.py) also exercise empty and populated data, tab focus, saved scroll, panes and hit testing. The offscreen matrix cannot simulate a real monitor hot-plug.

[Library](stoctave-library.webp) · [Compact](stoctave-compact.webp) · [Portrait](stoctave-portrait.webp) · [Light](stoctave-light.webp) · [Focus portrait](stoctave-focus-portrait.webp) · [Focus wide](stoctave-focus-wide.webp) · [EQ](stoctave-equalizer.webp)

## Responsiveness

Four alternating processes per tree ran [online_benchmark.py](../tools/online_benchmark.py) with 100,000 synthetic rows and a local FLAC. Two per tree also ran [library_benchmark.py](../tools/library_benchmark.py) with 100 copies, five idle seconds and 12 playback seconds. The header comparison isolates the layout commit. The combined development runs included the queue, audio and discovery changes. Values are medians of runs on a shared VM with warm filesystem caches. Background load varied. Each pair has its own baseline.

| Metric | Header baseline | Header revision | Combined baseline | Combined revision |
| --- | ---: | ---: | ---: | ---: |
| Offline first paint, ms | 303.77 | 336.44 | 306.90 | 310.03 |
| First local output, ms | 5.21 | 5.32 | 5.07 | 5.27 |
| Search p50 / p95, ms | 0.70 / 1.01 | 0.67 / 0.79 | 0.69 / 0.87 | 0.71 / 1.11 |
| Scroll and redraw p95, ms | 43.80 | 40.41 | 48.98 | 45.82 |
| Idle CPU, ms per 5 s | 61.05 | 55.35 | 97.30 | 76.30 |
| Idle RSS, MiB | 121.35 | 121.75 | 121.45 | 121.55 |
| Playing CPU, ms per 12 s | 709.10 | 694.80 | 836.15 | 818.10 |
| Playing RSS, MiB | 125.75 | 126.10 | 125.85 | 125.90 |

The first layout pass included an unusually slow first process on both revisions. Repeating the full comparison reduced the first-paint difference from 33 to 3 ms. Search p95 varied from 0.77 to 2.17 ms in the combined baseline and 0.95 to 2.11 ms in the candidate. Reusing one 100,000-row FTS catalog for four alternating processes per build, each reading 320 distinct six-digit recording numbers, gave p95 ranges of 0.784–0.906 and 0.829–0.924 ms. This leaves a small possible cost. No speedup is claimed.

Import ranged from 372–417 to 408–409 files/s. One 39 ms unchanged rescan prompted 24 additional warm rescans per build with 100 copies of 15 tagged FLACs. Median time was 3.02 vs 3.17 ms, p95 6.83 vs 9.00 ms. Linux process read_bytes increased by zero on both runs. Physical cold-start measurements and a native 100,000-recording collection are outstanding.

[Session stress](../tools/session_benchmark.py) used 15 tagged FLACs, five covers and a 100,000-position queue. The 70-second runs included two scans and five changes. Event-loop p95 / maximum went from 11.35 / 73.42 to 11.23 / 77.01 ms. The maximum occurred within 80 ms of startup, before scanning. The largest observed state save took 29.91 ms in the new build. The earlier 108 ms interval did not reproduce. RSS grew from 121.82 to 125.31 MiB. With VU and scope enabled separately for 45 seconds, maxima were 80.34 and 74.91 ms. None of the four runs showed a clocked software handoff gap above 50 ms. The meter uses GStreamer levels. Scope reads at most 256 frames from the latest sink sample on the GUI poll and drops intervening frames. No additional streaming callback or timer drives drawing.

Use the same collection and pass --seconds 28800 --queue 100000 for an eight-hour run. The harness bounds interval storage and retains the maximum. An overnight device-switch test, hardware underrun measurements and matched Windows comparison remain open. Full-screen reactive scenes remain deferred.

## Audio and transitions

[Headroom capture](../tools/headroom.py) sends 48,000 signed 16-bit samples per tone through the player at 98% full scale. The table counts samples at either integer rail with ReplayGain, +6 dB preamp and +6 dB on the corresponding band.

| Frequency | Track gain | Album gain | Automatic headroom, both modes | Soft limiter alone, track gain |
| --- | ---: | ---: | ---: | ---: |
| 119 Hz | 31,874 | 31,684 | 0 | 0 |
| 947 Hz | 31,941 | 31,750 | 0 | 0 |
| 3,770 Hz | 31,957 | 31,757 | 0 | 0 |

Flat output with protection off and on matched every input sample. Negative preamp controls also passed. Automatic headroom reserves positive preamp and band boosts plus 1 dB before EQ. It can reduce volume substantially. The optional soft limiter negotiates floating-point audio and changes peaks. The post-DSP indicator holds a possible overload for two seconds at or above −0.001 dBFS. It cannot detect every earlier distortion or intersample peak.

[Parametric probe](../tools/parametric_check.py) set a 997 Hz peak filter with a 300 Hz bandwidth to −6 dB. The responses at 119, 997 and 3,770 Hz were −0.008, −6.000 and −0.045 dB. The shipping EQ retains its ten bands pending preset migration and interaction tests. Headphone compensation can be saved as a named output’s tuning and recalled explicitly. Volume stays independent. Bypass retains settings. A simulated disconnect restored the system output at the saved playback position while retaining the preferred device. Automatic rate switching awaits hardware verification.

[Boundary capture](../tools/transition_check.py) now wakes on EOS instead of sleeping after the preceding track has ended. The app queues a Qt notification and retains its periodic fallback. Queue edits still invalidate local preparation. Server requests remain lazy, so speculative playback and listens are avoided.

| Transition | Normal gap, ms | 75 ms added to each stream request, ms |
| --- | ---: | ---: |
| Adjacent CUE segments | 0.93 | Local only |
| Server to server | 6.22 | 82.19 |
| Local to server | 10.70 | 84.35 |
| Server to local | 5.50 | 5.26 |
| 48 to 44.1 kHz | 5.95 | Local only |

Every boundary preserved the exact reference PCM. These are single clocked software measurements. The earlier harness included extra polling sleep. Gaps include scheduling, setup and server delays and do not establish gapless remote playback.

## Audit and recovery

- **Queue** — queue_model owns occurrence order and the undo snapshot. All 24 permutations × three downward moves matched drag after unshuffle. Tests cover repeated IDs, priority positions, multiple selection, stale undo and restart.
- **Catalog and discovery** — library, matching, lookup and discovery_extras_ui keep confirmed release IDs apart within a title and credited artist. Unconfirmed tracks share a separate fallback group across discs. Old two-field links still span editions. Unfinished albums have both played and unplayed tracks. Forgotten favorites use a 30-day cutoff. The health report reads the index only. Duplicate review hashes matching sizes on request. Classical browsing reads local embedded tags in pages of 100 matches, skips unavailable and unsupported formats and can be canceled.
- **Audio and interface** — playback, app, settings, responsive, equalizer and ui were reviewed for device fallback, EOS, gain staging, visibility, layout and keyboard behavior. Importable appearance presets and in-window shortcuts remain available. Global shortcut registration and detachable panels still need native desktop integration.
- **Recovery** — backup and tags now stage same-filesystem replacements. Cancellation left all three previous archives intact. Partial tag undo restored an originally absent field, retained unrelated metadata and refused another editor’s changes. Undo is session-only and covers the last batch.
- **Tests** — 170 run locally, 167 passed. Windows PowerShell, session D-Bus and native X11 pointer drag require separate runners. Ten header, queue, edition, recovery and playback checks passed against an extracted Debian package. See [Windows hardware checks](windows.md#physical-verification-matrix) and the [Flatpak pilot](flatpak.md). Account, provider and physical-device gates remain in [issue 17](https://github.com/thgzzs/stoctave-player/issues/17).
