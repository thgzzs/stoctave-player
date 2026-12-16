# Reordering measurements for 0.13.1

The same [benchmark](../tools/reorder_benchmark.py) ran against both source trees on Linux with Qt offscreen. The profiles used synthetic, already ordered stations and no active playback. After two warmups, the test alternated the first two rows 20 times. Each timing includes the move handler, one event pump and deferred widget deletion. It excludes initialization, the final queue flush and physical display latency. The queue now schedules session writes within a 200 ms window, so a short run can finish before the first scheduled write.

| Entries | Radio 0.13.0 median / p95 (ms) | Radio 0.13.1 | Queue 0.13.0 median / p95 (ms) | Queue 0.13.1 |
| ---: | ---: | ---: | ---: | ---: |
| 10 | 4.37 / 4.96 | 2.51 / 4.73 | 10.38 / 15.03 | 2.01 / 4.44 |
| 100 | 5.79 / 8.65 | 2.47 / 5.25 | 11.46 / 14.45 | 2.66 / 5.38 |
| 1,000 | 10.54 / 12.56 | 2.46 / 3.25 | 13.16 / 15.38 | 2.31 / 2.88 |
| 5,000 | 33.47 / 48.15 | 3.15 / 8.05 | 13.64 / 15.85 | 2.83 / 3.28 |
| 10,000 | 62.30 / 68.44 | 2.59 / 3.72 | 14.34 / 16.78 | 2.83 / 3.14 |

Run from a checkout with the player dependencies installed. For the baseline, point PYTHONPATH at the 0.13.0 src directory while using this same script.

```sh
QT_QPA_PLATFORM=offscreen PYTHONPATH=src python3 tools/reorder_benchmark.py
```

A separate playlist test moved rows 1, 3 and 5 before row 10 and undid the move. All entries pointed to the same station with distinct occurrence IDs. Move and undo medians use ten iterations after a warmup. Save time is one synchronous catalog commit per size, including order capture and persistent undo history.

| Entries | Move (ms) | Undo (ms) | Save (ms) |
| ---: | ---: | ---: | ---: |
| 1,000 | 0.44 | 0.46 | 10.35 |
| 10,000 | 0.80 | 0.79 | 27.35 |
| 50,000 | 2.63 | 2.94 | 139.65 |

The app uses the maintenance worker for saves of 1,000 or more entries when available. The first manual order of unranked stations, a pin change, crossing a queue page and long-distance moves can cost more than nearby moves. Physical Windows pointer latency and audio continuity during sustained dragging remain open in [issue #17](https://github.com/thgzzs/stoctave-player/issues/17).
