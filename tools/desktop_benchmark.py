"""Compare Songs scrolling and splitter layout on a generated offline catalog (Linux)."""
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from PySide6.QtWidgets import QApplication
from stoctave.app import Window
from stoctave.library import Catalog
from stoctave.playback import AudioEngine, Gst


def main():
    app = QApplication([])
    app.setStyle("Fusion")
    Gst.init(None)
    with TemporaryDirectory() as folder:
        db = Catalog(folder)
        db.configure("preferences", dict(offline=True, reduce_motion=True))
        db.write("""WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<99999)
            INSERT INTO tracks(path,title,artist,album,album_artist,genre,year,disc,number,mtime,
                size,codec,duration,rate,depth,channels,bitrate,artwork,added)
            SELECT 'local/'||x,'Track '||x,'Artist '||(x/100),'Album '||(x/10),'','Jazz','',1,
                x%10+1,0,0,'FLAC',160000,48000,24,2,0,'',0 FROM n""")
        w = Window(db, AudioEngine(Gst.ElementFactory.make("fakesink")))
        w.resize(1440, 900)
        w.show()
        w.navigate("Songs")
        app.processEvents()
        bar = w.active_table.verticalScrollBar()
        for mode in ("scroll", "resize"):
            values = []
            for i in range(70):
                start = perf_counter()
                if mode == "scroll":
                    bar.setValue((i+1) * 115)
                else:
                    w.resize(1400 - abs(35-i)*25, 760)
                app.processEvents()
                values.append(1000 * (perf_counter() - start))
            print(mode, "median ms", round(median(values[10:]), 2))
        rss = next(line for line in Path("/proc/self/status").read_text().splitlines() if line.startswith("VmRSS"))
        print("RSS MiB", round(int(rss.split()[1]) / 1024, 1))
        w.close()


if __name__ == "__main__":
    main()
