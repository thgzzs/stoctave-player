# Stoctave brand assets

The S-shaped ribbon and its central pulse sit on a rounded octagon that darkens by 8% from top left to bottom right. The desktop renders the mark with the current theme accent, and the exported lockups pair it with the Stoctave name in Geist.

| Asset | Use |
| --- | --- |
| [Lavender lockup](stoctave-light.png) | Transparent version for dark backgrounds |
| [Violet lockup](stoctave-dark.png) | Transparent version for light backgrounds |
| [App icon](../../src/stoctave/stoctave.png) | 256 px PNG used by the desktop launcher |
| [Windows icon](../../packaging/stoctave.ico) | Seven rendered sizes from 16 to 256 px |
| [Brand cover](stoctave-cover.webp) | Octagonal ribbon with a soft halo and concentric rings |

Regenerate the lockups, icons, and cover with `PYTHONPATH=src python tools/draw_icon.py` from the project root. The mark is defined in [brand.py](../../src/stoctave/brand.py).
