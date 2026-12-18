"""Native Stoctave application and interaction controller."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from sqlite3 import Error as DatabaseError

from PySide6.QtCore import QEvent, QSize, QSignalBlocker, QStandardPaths, QThread, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QImageReader, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QBoxLayout, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QInputDialog, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMessageBox, QPlainTextEdit, QScrollArea, QSizePolicy, QSlider,
    QSplitter, QStackedWidget, QSystemTrayIcon, QWidget,
)

from . import browse, connectivity, details as detail_ui, playback, scan_trace, sources
from .folders import MusicFolders
from .brand import app_icon, brand_pixmap
from .i18n import apply_popup_language, translate
from .identity import APP_NAME, PROFILE_ID
from .library import OFFLINE, PAGE, RULES, Catalog, clock, parse_search, path_range, read_playlist, scan
from .loudness import analyze, fallback_gain
from .lyrics import selected_lyrics, read_lyrics_file
from .lyric_view import LyricsView
from .playback import AudioEngine, PlayQueue
from .queue_model import QueueEdit
from .responsive import AdaptiveRow, FocusStage, LibraryHeader, PageBody
from .settings import SettingsPage
from .tags import FIELDS, MULTIPLE, REPLAYGAIN_FORMATS, apply_tags, prepare_tags, validate_tags
from .ui import (CheckBox, ICON_EDGE, MIN_TARGET, PLAY_EDGE,
    ActionGrid, AlbumCard, AlbumDetailLayout, AlbumGrid, Artwork, Canvas, ChoiceBox, CollectionRow, ElidedLabel,
    FittedLabel, GlassPanel, NumberField, PageFade, PlayerMenu,
    RADIUS_PANEL, RADIUS_TRANSPORT, RADIUS_XL, SearchEdit, QUEUE_DISPLAY, QueueList, Spectrum, TrackModel, TransportSlider, WheelScroll, WindowChrome, button, chosen, icon, label,
    register_fonts, rule, stack, stylesheet, table, theme_palette, widget_palette,
)
from .waveform import WaveformLoader

NAV = (
    ("Home", "home"), ("Songs", "music"), ("Albums", "albums"), ("Artists", "artist"),
    ("Genres", "genre"), ("Folders", "folder"), ("Explore", "explore"), ("Favorites", "heart"), ("Listening history", "history"),
)
DEFAULT_DSP = dict(replaygain=False, album_gain=False, bands=[0] * 10, preamp=0, balance=0,
                   spectrum=False, spectrum_bands=32, auto_headroom=False, limiter=False, bypass=False)
QUEUE_PAGE_SIZE = 100


class ScanThread(QThread):
    register = Signal(object)
    update = Signal(int, int, int)
    completed = Signal(object)

    def __init__(self, catalog, paths, parent, reason):
        super().__init__(parent)
        self.catalog = catalog
        self.paths = paths
        self.reason = reason
        self.availability_changed = False
        self.watched = parent.folders.watcher.directories()
        self.roots = parent.folders.roots.copy()
        self.register.connect(parent.folders.register, Qt.ConnectionType.BlockingQueuedConnection)

    def changed(self):
        self.availability_changed = True

    def run(self):
        try:
            scan_trace.mark("start", self.reason, len(self.paths))
            result = scan(self.catalog, self.paths, playback, self.update.emit, self.isInterruptionRequested,
                          watched=self.watched, register=self.register.emit, roots=self.roots,
                          targeted=self.reason == "event", on_availability=self.changed)
        except Exception as error:
            result = (0, 0, 1, [str(error)])
        scan_trace.mark("end", self.reason, len(self.paths), updated=result[0], unchanged=result[1],
                        failed=result[2], canceled=self.isInterruptionRequested())
        self.completed.emit(result)


class MaintenanceThread(QThread):
    progress = Signal(int, int)

    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action
        self.result = None
        self.error = ""

    def run(self):
        last_update = 0.0

        def progress(done, total):
            nonlocal last_update
            now = time.monotonic()
            if done == total or now - last_update >= .15:
                last_update = now
                self.progress.emit(done, total)
        try:
            self.result = self.action(self.isInterruptionRequested, progress)
        except (OSError, ValueError, DatabaseError) as error:
            self.error = str(error)


class Window(QMainWindow):
    end_pending = Signal()
    custom_chrome = sys.platform == "win32"

    def __init__(self, catalog, engine):
        super().__init__()
        self.chrome = None
        self.fullscreen_was_maximized = False
        if self.custom_chrome:
            self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        register_fonts()
        self.db = catalog
        self.engine = engine
        self.art = Artwork(catalog.artwork)
        stored = catalog.session_settings()
        self.state = stored.get("session", {})
        self.settings = stored.get("preferences", {})
        browse.appearance_defaults(self.settings)
        connectivity.set_offline(self.settings.get("offline", False))
        self.pins = stored.get("pins", [])
        self.dsp = DEFAULT_DSP | self.settings.get("dsp", {})
        self.queue = PlayQueue(self.state)
        self.queue_dirty = False
        self.queue_save_timer = QTimer(self)
        self.queue_save_timer.setSingleShot(True)
        self.queue_save_timer.timeout.connect(self.save_state)
        self.saved_preferences = dict(self.settings)
        self.saved_position = stored.get("play_offset", self.state.get("offset", 0))
        self.current = None
        self.seek_track = None
        self.waveforms = WaveformLoader(self, self.db.directory)
        self.waveforms.updated.connect(self.update_waveform)
        self.is_playing = False
        self.radio_timer = sources.RadioTimer()
        self.radio_pending = None
        self.radio_urls = []
        self.release_history = ()
        self.update_pending = None
        self.update_last_check = stored.get("update_last_check", 0)
        self.radio_now = ("", "")
        self.radio_retries = 0
        self.radio_index = 0
        self.radio_discovery_id = ""
        self.radio_rechecked = False
        self.radio_probe = False
        self.radio_tried = set()
        self.radio_retry_at = self.radio_start_by = None
        self.counted = False
        self.restoring_backup = False
        self.tag_undo = []
        self.listenbrainz = None
        self.position = self.saved_position
        self.volume = min(100, max(0, self.settings.get("volume", 74)))
        self.muted = self.settings.get("muted", False)
        self.selection = ("Home", None)
        self.history = [self.selection]
        self.history_index = 0
        self.snapshots = {}
        self.page_numbers = {}
        self.list_positions = {}
        self.active_collection = None
        self.sort = "title"
        self.album_grid = self.settings.get("album_grid", True)
        self.group_page = 0
        self.active_table = None
        self.inspect_view = "Playing"
        self.queue_page = 0
        self.queue_selection = ()
        self.queue_focus = False
        self.queue_undo = None
        self.levels = ()
        self.signal_polled_at = 0.0
        self.inspect_visible = self.settings.get("inspector", True)
        self.sidebar_visible = self.settings.get("sidebar", True)
        self.compact_pane = None
        self.mode = ""
        QApplication.instance().screenRemoved.connect(self.keep_on_screen, Qt.ConnectionType.QueuedConnection)
        self.scan_thread = None
        self.maintenance = None
        self.tray = None
        self.windows_media = None
        self.windows_taskbar = None
        self.mpris = None
        if sys.platform == "win32":
            from .windows_taskbar import WindowsTaskbar
            self.windows_taskbar = WindowsTaskbar()
        self.media_snapshot = None
        self.scan_callbacks = []
        self.pending_imports = []
        self.scan_reasons = set()
        self.closing = False
        self.closed = False
        self.force_quit = False
        self.settings_view = None
        self.equalizer_popup = None
        self.settings_tab = 0
        self.close_waiters = set()
        self.discovery_workers = []
        self.tray_tip_sent = False
        self.notice = ""
        self.lyrics = []
        self.server_passwords = {}
        self.server_clients = {}
        self.stream_cap = 0
        self.server_pending = None
        self.failed_server_key = None
        self.server_connect_by = None
        self.setWindowTitle(APP_NAME)
        screen = self.screen().availableGeometry()
        self.setMinimumSize(455, 380)
        # Leave room for native window decorations on small displays.
        self.resize(min(self.ui_size(1440), screen.width() - 24), min(self.ui_size(900), screen.height() - 56))
        self.setAcceptDrops(True)
        self.shortcut_keys = []
        self.build()
        self.render()
        self.install_shortcuts()
        self.configure_tray()
        try:
            self.engine.configure_dsp(**self.output_dsp(self.dsp, self.settings.get("transport_spectrum", True)))
            self.engine.configure_buffer(self.settings.get("buffer_ms", 0))
            device = self.settings.get("device", "")
            if device and not self.engine.sink and not self.engine.choose_device(device):
                self.notify("Saved output unavailable. Using the system default.")
        except RuntimeError as error:
            self.notify(str(error))
        self.engine.volume(self.volume / 100, self.muted)
        resume = self.db.track(self.state.get("current"))
        if resume is not None and not resume.missing and (resume.streamed or Path(resume.path).is_file()):
            self.open_track(resume.id, playing=False, offset=min(self.position, resume.duration or self.position))
            self.render()
        self.audio_timer = QTimer(self)
        self.audio_timer.timeout.connect(self.poll_audio)
        self.audio_timer.start(90)
        self.end_pending.connect(self.poll_end, Qt.ConnectionType.QueuedConnection)
        self.engine.wake_on_end(self.end_pending.emit)
        self.save_timer = QTimer(self)
        self.save_timer.timeout.connect(self.save_state)
        self.save_timer.start(5000)
        self.folders = MusicFolders(self, self.db.directory)
        self.folders.changed.connect(self.folder_changes)
        self.refresh_roots()
        self.rescan_timer = QTimer(self)
        self.rescan_timer.timeout.connect(self.rescan)
        self.rescan_timer.start(30 * 60_000)
        self.backup_timer = QTimer(self)
        self.backup_timer.setInterval(60 * 60_000)
        self.backup_timer.timeout.connect(self.check_backup)
        if self.settings.get("daily_backup"):
            self.backup_timer.start()
            QTimer.singleShot(60_000, self, self.check_backup)
        self.folders.retry.connect(lambda paths: self.import_paths(paths, reason="recovery"))
        if sys.platform.startswith("linux") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            from .mpris import Mpris

            self.mpris = Mpris(self)
        if self.folders.roots:
            QTimer.singleShot(1000, lambda: self.rescan("startup"))
        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(self.check_updates_background)
        if self.settings.get("auto_update", False):
            self.update_timer.start(30 * 60_000)
            QTimer.singleShot(10000, self, self.check_updates_background)
        if sys.platform == "win32":
            QTimer.singleShot(0, self, self.report_update_result)

    def report_update_result(self):
        result = self.db.directory / "update-result.txt"
        try:
            if result.is_file():
                self.notify(result.read_text(encoding="utf-8-sig").strip()[:800])
                result.unlink()
        except OSError:
            pass

    def colors(self):
        key = self.settings.get("theme"), self.settings.get("accent", "")
        if getattr(self, "_palette_key", None) != key:
            self._palette_key = key
            self._palette = theme_palette(*key)
        return self._palette

    def text(self, message):
        return translate(self.settings.get("language", "en"), message)

    def ui_size(self, value):
        return round(value * self.settings.get("scale", 100) / 100)

    def compact_window(self):
        return self.width() < max(1020, self.ui_size(1020)) or self.height() < self.ui_size(360)

    def control(self, name, image, action, *, style="icon", active=False, size=32):
        colors = self.colors()
        color = colors["text"] if not active else colors["accent"]
        if style == "round":
            color = colors["on_accent"]
        edge = max(MIN_TARGET, min(self.ui_size(size), round(size * 1.20)))
        control = button(self.text(name), action, style=style, picture=image, color=color, size=edge)
        control.setIconSize(QSize(min(self.ui_size(ICON_EDGE), 23), min(self.ui_size(ICON_EDGE), 23)))
        return control

    def build(self):
        if getattr(self, "explore_page", None):
            self.explore_page.hide()
            self.explore_page.deleteLater()
        self.explore_page = None
        if self.equalizer_popup:
            self.equalizer_popup.close()
            self.equalizer_popup.deleteLater()
            self.equalizer_popup = None
        self.art.set_theme(self.colors())
        apply_popup_language(self.settings.get("language", "en"))
        self.setWindowIcon(app_icon(self.colors()))
        self.control_colors = widget_palette(self.colors())
        self.setPalette(self.control_colors)
        self.setStyleSheet(stylesheet(self.colors(), self.settings.get("density", "Cozy"), self.settings.get("scale", 100)))
        main = self.canvas = Canvas(self.colors())
        main.setObjectName("main")
        shell = stack(main, margins=(8, 8, 8, 8), spacing=5)
        self.display_stack = QStackedWidget()
        self.display_stack.setObjectName("content")
        self.player_view = QWidget()
        self.player_view.setObjectName("content")
        self.display_stack.addWidget(self.player_view)
        shell.addWidget(self.display_stack, 1)
        base = stack(self.player_view, spacing=8)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(7)
        base.addWidget(self.split, 1)

        self.sidebar_state = None
        self.icon_rail = False
        self.rail = GlassPanel(self.colors(), radius=RADIUS_PANEL, vertical=True, floating=True)
        self.rail.setObjectName("rail")
        self.rail.setMinimumWidth(self.ui_size(171))
        self.rail.setMaximumWidth(390)
        self.rail_layout = stack(self.rail, margins=(15, 15, 15, 14), spacing=3)
        brand = QWidget()
        row = stack(brand, horizontal=True, margins=(7, 3, 0, 15), spacing=8)
        logo = label()
        logo.setPixmap(brand_pixmap(self.ui_size(29), self.devicePixelRatioF(), self.colors()["accent"]))
        row.addWidget(logo)
        self.wordmark = FittedLabel(APP_NAME, "wordmark")
        row.addWidget(self.wordmark, 1)
        self.close_navigation = self.control("Close navigation", "close", self.toggle_sidebar)
        self.close_navigation.hide()
        row.addWidget(self.close_navigation)
        self.rail_layout.addWidget(brand)
        navigation = QScrollArea()
        navigation.setWidgetResizable(True)
        navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        navigation.setStyleSheet("QScrollArea, QWidget#navigation {background:transparent}")
        nav = QWidget()
        nav.setObjectName("navigation")
        self.nav_layout = stack(nav, spacing=3)
        self.nav_signature = None
        self.nav_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        navigation.setWidget(nav)
        self.rail_layout.addWidget(navigation, 1)
        self.rail_layout.addWidget(rule())
        self.settings_entry = button(self.text("Settings"), self.preferences, style="nav", picture="settings", color=self.colors()["dim"])
        self.rail_layout.addWidget(self.settings_entry)
        self.split.addWidget(self.rail)

        self.center = QWidget()
        self.center.setObjectName("body")
        self.center.setMinimumWidth(min(450, max(324, self.ui_size(320))))
        self.center.installEventFilter(self)
        middle = stack(self.center)
        tools = QFrame()
        tools.setObjectName("tools")
        self.tools = tools
        bar = stack(tools, horizontal=True, margins=(12, 8, 12, 8), spacing=6)
        self.back_button = self.control("Back", "back", lambda: self.go(-1))
        self.forward_button = self.control("Forward", "forward", lambda: self.go(1))
        bar.addWidget(self.control("Toggle navigation", "leftpanel", self.toggle_sidebar))
        bar.addWidget(self.back_button)
        bar.addWidget(self.forward_button)
        self.search = SearchEdit()
        self.search.setPlaceholderText(self.text("Search local library"))
        self.search.setAccessibleName(self.text("Search local library"))
        self.search.setToolTip(self.text('Try artist:"Miles Davis", path:"Live Demos", codec:FLAC, or rating:4+'))
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(65)
        self.search.setMaximumWidth(self.ui_size(700))
        self.search.addAction(icon("search", self.colors()["dim"], 16), QLineEdit.ActionPosition.LeadingPosition)
        self.search_delay = QTimer(self.search)
        self.search_delay.setSingleShot(True)
        self.search_delay.setInterval(140)
        self.search_delay.timeout.connect(self.search_changed)
        self.search.textChanged.connect(lambda: self.search_delay.start())
        bar.addSpacing(6)
        bar.addWidget(self.search, 1)
        self.online_search = button(self.text("Search online"), self.search_online, style="flat", picture="online",
                                    color=self.colors()["accent"])
        self.online_search.setToolTip(self.text("Search online"))
        self.online_search.hide()
        self.search.textChanged.connect(self.update_search_toolbar)
        bar.addWidget(self.online_search)
        self.import_button = button(self.text("Add music"), self.import_menu, style="primary", picture="plus", color=self.colors()["on_accent"])
        self.import_button.setToolTip(self.text("Add music"))
        for action in (self.import_button, self.online_search):
            action.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        bar.addWidget(self.import_button)
        self.toolbar_settings = self.control("Settings", "settings", self.preferences)
        bar.addWidget(self.toolbar_settings)
        bar.addWidget(self.control("Toggle now playing", "rightpanel", self.toggle_inspector))
        middle.addWidget(tools)
        self.page = QWidget()
        self.page.setObjectName("content")
        pages = stack(self.page)
        self.library_header = LibraryHeader(self)
        pages.addWidget(self.library_header)
        self.page_layout = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.page_layout.setSpacing(0)
        pages.addLayout(self.page_layout, 1)
        self.page_transition = PageFade(self.page)
        middle.addWidget(self.page, 1)
        self.notice_label = label(self.notice, "muted")
        self.notice_label.setWordWrap(True)
        self.notice_label.setContentsMargins(22, 4, 22, 5)
        self.notice_label.setVisible(bool(self.notice) and self.settings.get("notifications", True))
        middle.addWidget(self.notice_label)
        self.split.addWidget(self.center)

        self.inspector = GlassPanel(self.colors(), radius=RADIUS_PANEL, vertical=True, floating=True)
        self.inspector.setObjectName("inspector")
        self.inspector.setMinimumWidth(self.ui_size(206))
        self.inspector.setMaximumWidth(400)
        self.inspect_layout = stack(self.inspector, margins=(16, 13, 16, 16), spacing=11)
        self.inspector_transition = PageFade(self.inspector)
        self.split.addWidget(self.inspector)
        self.split.setStretchFactor(0, 0)
        self.split.setStretchFactor(1, 1)
        self.split.setStretchFactor(2, 0)
        self.desktop_sizes = self.settings.get("panels", [self.ui_size(204), 930, self.ui_size(294)])
        self.split.setSizes(self.desktop_sizes)
        self.split.splitterMoved.connect(self.remember_panels)
        self.update_sidebars()

        player = QWidget()
        stack(player, margins=(0, 0, 0, 0)).addWidget(self.transport())
        base.addWidget(player)
        if self.custom_chrome:
            self.chrome = WindowChrome(self, main)
            shell.insertWidget(0, self.chrome)
        self.setCentralWidget(main)
        if self.chrome:
            self.chrome.sync()
        self.update_transport()
        self.update_inspector()
        if self.mode:
            self.set_mode(self.mode)

    @staticmethod
    def empty(layout):
        while (item := layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
            elif item.layout():
                Window.empty(item.layout())

    def notify(self, text):
        text = self.text(text)
        self.notice = text
        self.notice_label.setText(text)
        self.notice_label.setVisible(bool(text) and self.settings.get("notifications", True))
        self.notice_label.setToolTip(text)

    def sidebar(self, playlists=None):
        if playlists is None:
            playlists = self.db.query("SELECT id,name,rules IS NOT NULL,folder FROM playlists "
                                      "ORDER BY folder COLLATE NOCASE,name COLLATE NOCASE")
        signature = (self.icon_rail, tuple(self.settings.get("hidden_nav", [])), playlists)
        if signature == self.nav_signature:
            for target, (entry, picture) in self.nav_entries.items():
                active = self.selection == target
                if entry.property("chosen") != active:
                    chosen(entry, active)
                    entry.setIcon(icon(picture, self.colors()["accent" if active else "dim"]))
            return
        self.nav_entries = {}
        self.nav_signature = signature
        self.empty(self.nav_layout)
        heading = label(self.text("Library").upper(), "caption")
        heading.setContentsMargins(10, 2, 0, 5)
        if self.icon_rail:
            heading.hide()
        self.nav_layout.addWidget(heading)
        for title, picture in NAV:
            if title in self.settings.get("hidden_nav", []):
                continue
            if title == "Favorites":
                self.nav_layout.addSpacing(6)
                self.nav_layout.addWidget(rule())
                self.nav_layout.addSpacing(4)
            entry = button(self.text("Discover" if title == "Explore" else title),
                           lambda _checked=False, page=title: self.navigate(page), style="nav",
                           picture=picture, color=self.colors()["accent"] if self.selection == (title, None) else self.colors()["dim"])
            self.nav_entries[title, None] = entry, picture
            entry.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            if self.icon_rail:
                entry.setText("")
                entry.setFixedHeight(34)
                entry.setStyleSheet("padding: 0px; text-align: center")
            chosen(entry, self.selection == (title, None))
            self.nav_layout.addWidget(entry)
        self.nav_layout.addSpacing(10)
        self.nav_layout.addWidget(rule())
        if self.icon_rail:
            self.nav_layout.addWidget(self.control("Playlists", "list", self.playlist_chooser),
                                      0, Qt.AlignmentFlag.AlignHCenter)
            return
        playlist_header = QWidget()
        header = stack(playlist_header, horizontal=True, margins=(10, 0, 0, 0))
        header.addWidget(label(self.text("PLAYLISTS"), "caption"), 1)
        header.addWidget(self.control("New playlist", "plus", self.playlist_menu, size=30))
        self.nav_layout.addWidget(playlist_header)
        folder = ""
        for key, name, rules, category in playlists:
            if category != folder:
                folder = category
                heading = ElidedLabel(category, "caption")
                heading.setContentsMargins(10, 5, 0, 3)
                self.nav_layout.addWidget(heading)
            entry = button(name, lambda _checked=False, key=key: self.navigate("Playlist", key), style="nav",
                           picture="genre" if rules else "list", color=self.colors()["dim"])
            self.nav_entries["Playlist", key] = entry, "genre" if rules else "list"
            chosen(entry, self.selection == ("Playlist", key))
            self.nav_layout.addWidget(entry)

    def playlist_chooser(self):
        menu = PlayerMenu(self)
        menu.addAction(self.text("New playlist"), self.playlist_menu)
        for key, name in self.db.query("SELECT id,name FROM playlists ORDER BY name COLLATE NOCASE"):
            menu.addAction(name, lambda checked=False, k=key: self.navigate("Playlist", k))
        menu.exec(self.rail.mapToGlobal(self.rail.rect().topRight()))

    def preference(self, key, default=None):
        return self.settings.get("views", {}).get(self.selection[0], {}).get(key, default)

    def capture_page(self):
        self.page_numbers[self.selection] = self.group_page
        if self.active_collection is not None:
            self.list_positions[self.selection] = (self.active_collection.verticalScrollBar().value(),
                                                   self.active_collection.currentRow())
        scroll = getattr(self, "active_scroll", None)
        outer = scroll.verticalScrollBar().value() if scroll else 0
        if self.active_table:
            widget = self.active_table
            row = widget.currentIndex().row()
            self.snapshots[self.selection] = (outer, widget.verticalScrollBar().value(), row)
        elif scroll:
            self.snapshots[self.selection] = (outer, 0, -1)

    def reveal_page(self):
        if self.compact_pane == "navigation" or (self.center.isHidden() and self.compact_pane == "inspector"):
            self.compact_pane = None
            self.update_sidebars()

    def navigate(self, view, group=None):
        self.reveal_page()
        target = (view, group)
        transitioning = target != self.selection
        self.page_transition.clear()
        fade = transitioning and view != "Search" and self.motion_enabled()
        if transitioning:
            self.capture_page()
            self.history = self.history[:self.history_index + 1]
            self.history.append(target)
            self.history_index += 1
            self.selection, self.group_page = target, self.page_numbers.get(target, 0)
            self.sort = "played" if view == "Recently played" else "album" if view == "Album" else self.preference("sort", "title")
        if view != "Search" and self.search.text():
            with QSignalBlocker(self.search):
                self.search.clear()
            self.update_search_toolbar()
        self.render()
        self.page_transition.show(fade)

    def motion_enabled(self):
        return not self.settings.get("reduce_motion", False)

    def go(self, step):
        if 0 <= self.history_index + step < len(self.history):
            self.reveal_page()
            self.page_transition.clear()
            fade = self.motion_enabled()
            self.capture_page()
            self.history_index += step
            self.selection = self.history[self.history_index]
            self.group_page = self.page_numbers.get(self.selection, 0)
            self.sort = "played" if self.selection[0] == "Recently played" else "album" if self.selection[0] == "Album" else self.preference("sort", "title")
            search = self.selection[1] if self.selection[0] == "Search" else ""
            with QSignalBlocker(self.search):
                self.search.setText(search)
            self.update_search_toolbar()
            self.render()
            self.page_transition.show(fade)

    def search_changed(self):
        text = self.search.text().strip()
        if text:
            if self.selection[0] == "Search":
                self.selection = ("Search", text)
                self.history[self.history_index] = self.selection
                self.render()
            else:
                self.navigate("Search", text)
        elif self.selection[0] == "Search":
            self.go(-1)

    def search_online(self):
        query = self.search.text().strip()
        if query:
            self.search_delay.stop()
            self.search_changed()
            self.navigate("Explore")
            self.explore_page.search_online(query)

    def heading(self, layout, title, action=None, go=None, subtitle=None, *, control=None):
        row = QWidget()
        line = stack(row, horizontal=True, spacing=8)
        info = QWidget()
        indent = stack(info, spacing=3)
        title = label(self.text(title), "heading" if subtitle is not None else "section")
        title.setWordWrap(True)
        if subtitle is not None:
            title.setMinimumHeight(max(title.fontMetrics().height(), self.library_header.toggle.height()))
        indent.addWidget(title)
        if subtitle:
            detail = label(self.text(subtitle), "muted")
            detail.setWordWrap(True)
            indent.addWidget(detail)
        line.addWidget(info, 1)
        if control:
            line.addWidget(control, 0, Qt.AlignmentFlag.AlignTop)
        elif action:
            line.addWidget(button(self.text(action), go, style="flat"))
        layout.addWidget(row)

    def scroll_body(self):
        scroll = QScrollArea()
        WheelScroll(scroll, self.motion_enabled)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = PageBody()
        layout = body.flow
        scroll.setWidget(body)
        self.page_layout.addWidget(scroll)
        self.active_scroll = scroll
        return layout

    def render(self):
        self.sidebar()
        self.back_button.setEnabled(self.history_index > 0)
        self.forward_button.setEnabled(self.history_index < len(self.history) - 1)
        self.active_table = None
        self.active_scroll = self.active_collection = None
        self.playlist_panel = None
        self.feature_play = self.resume_panel = None
        self.page_lyrics = None
        if self.explore_page and self.page_layout.indexOf(self.explore_page) >= 0:
            self.page_layout.removeWidget(self.explore_page)
            self.explore_page.hide()
        self.empty(self.page_layout)
        view, detail = self.selection
        self.library_header.setVisible(view in LibraryHeader.destinations)
        if view in LibraryHeader.destinations and view != "Home":
            self.library_header.set_page(view)
            self.page.layout().activate()
        if view == "Explore":
            from .explore import ExplorePage

            if self.explore_page is None:
                self.explore_page = ExplorePage(self)
            self.page_layout.addWidget(self.explore_page, 1)
            self.explore_page.show()
            self.explore_page.refresh_local()
        elif view == "Home":
            self.home(self.scroll_body())
        elif view == "Listening history":
            self.history_page(self.scroll_body())
        elif view == "Track":
            self.song_page(self.scroll_body(), detail)
        elif view == "Albums":
            self.albums_page()
        elif view == "Artists":
            self.artists_page()
        elif view in ("Genres", "Folders"):
            self.group_page_view(self.scroll_body(), view)
        else:
            self.track_page(view, detail)
        outer, position, row = self.snapshots.get(self.selection, (0, 0, -1))
        if self.active_table:
            if 0 <= row < self.active_table.model().rowCount():
                self.active_table.selectRow(row)
            bar = self.active_table.verticalScrollBar()
            bar.setValue(position)
            if position:
                QTimer.singleShot(0, bar, lambda b=bar: b.setValue(position))
        if self.active_collection is not None and self.selection in self.list_positions:
            top, index = self.list_positions[self.selection]
            if 0 <= index < self.active_collection.count():
                self.active_collection.setCurrentRow(index)
            bar = self.active_collection.verticalScrollBar()
            QTimer.singleShot(0, bar, lambda b=bar: b.setValue(top))
        if self.active_scroll:
            self.active_scroll.verticalScrollBar().setValue(outer)
            if outer:
                bar = self.active_scroll.verticalScrollBar()
                # Grid columns settle before styled tile heights. A temporary
                # smaller range can clamp a saved position near the last row.
                def restore_scroll():
                    bar.setValue(outer)
                    if self.selection[0] in ("Albums", "Artists"):
                        def resized(low, high):
                            if bar.value() == resized.previous:
                                bar.setValue(outer)
                            resized.previous = min(outer, high)

                        resized.previous = bar.value()
                        bar.rangeChanged.connect(resized)
                        QTimer.singleShot(150, bar, lambda: bar.rangeChanged.disconnect(resized))

                QTimer.singleShot(0, bar, restore_scroll)
        if self.inspect_view == "Playing" and self.song_is_current() != self.companion_inspector:
            self.update_inspector()

    def home(self, layout):
        count, albums = self.db.local_counts()
        tracks_label = self.text("track" if count == 1 else "tracks")
        albums_label = self.text("album" if albums == 1 else "albums")
        self.library_header.set_page("Home", f"{count:,} {tracks_label}  ·  {albums:,} {albums_label}")
        if not count:
            self.first_run(layout)
        recent = self.db.tracks(view="Recently played", sort="played", limit=1) if count else []
        resume = self.current if self.current and not self.current.live else next(iter(recent), None)
        for section in browse.home_sections(self.settings):
            if section in self.settings.get("hidden_shelves", []):
                continue
            if section == "Continue listening" and resume and not resume.missing:
                self.hero(layout, resume, True)
            elif section == "Pinned" and self.pins:
                self.pinned_section(layout)
            elif section == "Recently played tracks" and recent:
                self.heading(layout, section, "View all", lambda: self.navigate("Recently played"))
                self.track_table(layout, lambda offset, limit: self.db.tracks(
                    view="Recently played", sort="played", offset=offset, limit=limit), limit=4)
            elif section == "Recently added albums" and count:
                covers = self.db.albums(limit=6, editions=True)
                if covers:
                    self.heading(layout, section, "View all", lambda: self.navigate("Albums"))
                    self.album_cards(layout, covers)
                elif not recent:
                    self.heading(layout, "Recently added tracks", "View songs", lambda: self.navigate("Songs"))
                    self.track_table(layout, lambda offset, limit: self.db.tracks(
                        sort="added", offset=offset, limit=limit), limit=4)
            elif section == "Radio":
                self.radio_shortcuts(layout)
        if count:
            layout.addWidget(button(self.text("From your library"), self.show_local, style="flat"),
                             0, Qt.AlignmentFlag.AlignLeft)
        layout.addStretch(1)

    def show_radio_library(self):
        self.navigate("Explore")
        self.explore_page.switch("Radio")

    def radio_shortcuts(self, layout):
        recent = self.db.setting("recent_stations", [])[:6]
        lookup = self.db.track_map(recent)
        rows = self.db.query("""SELECT id,name FROM radio_stations WHERE saved=1
            ORDER BY favorite DESC,station_order IS NULL,station_order,name COLLATE NOCASE LIMIT 4""")
        items = {-key: name for key, name in rows}
        items.update({key: lookup[key].title for key in recent if key in lookup})
        if items:
            self.heading(layout, "Radio", "View all", self.show_radio_library)
            controls = [button(name, lambda checked=False, k=key: self.play_track(k), style="nav", picture="play",
                               color=self.colors()["accent"]) for key, name in list(items.items())[:6]]
            layout.addWidget(ActionGrid(controls, columns=2))

    def show_local(self):
        from .discovery_extras_ui import show_local
        show_local(self)

    def pinned_section(self, layout):
        self.heading(layout, "Pinned", "Edit pins", self.edit_pins)
        playlists = dict(self.db.query("SELECT id,name FROM playlists WHERE rules IS NOT NULL"))
        panel = GlassPanel(self.colors())
        entries = stack(panel, margins=8, spacing=3)
        for pin in self.pins:
            view, detail = pin["view"], pin["detail"]
            title = playlists.get(detail, pin["title"]) if view == "Playlist" else pin["title"]
            icon_key = {"Album": "albums", "Group": "folder", "Playlist": "queue"}[view]
            target = tuple(detail) if isinstance(detail, list) else detail
            entries.addWidget(button(title, lambda checked=False, v=view, d=target: self.navigate(v, d),
                                     style="nav", picture=icon_key, color=self.colors()["dim"]))
        layout.addWidget(panel)

    def pin_control(self, view, detail, title):
        stored = list(detail) if isinstance(detail, tuple) else detail

        def existing():
            return next((item for item in self.pins if (item["view"], item["detail"]) == (view, stored)), None)

        def refresh():
            pinned = existing() is not None
            chosen(control, pinned)
            name = self.text("Unpin from Home" if pinned else "Pin to Home")
            control.setToolTip(name)
            control.setAccessibleName(name)

        def toggle():
            if pin := existing():
                self.pins.remove(pin)
            else:
                self.pins.append({"view": view, "detail": stored, "title": title})
            self.db.configure("pins", self.pins)
            refresh()

        control = self.control("Pin to Home", "pin", toggle, size=30)
        refresh()
        return control

    def edit_pins(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.text("Edit pins"))
        dialog.resize(410, 310)
        layout = stack(dialog, margins=14, spacing=9)
        entries = QListWidget()
        entries.setAccessibleName(self.text("Pinned"))
        entries.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        for pin in self.pins:
            item = QListWidgetItem(pin["title"])
            item.setData(Qt.ItemDataRole.UserRole, pin)
            entries.addItem(item)
        layout.addWidget(entries, 1)
        controls = QWidget()
        row = stack(controls, horizontal=True, spacing=7)

        def move(step):
            index = entries.currentRow()
            if index >= 0 and 0 <= index + step < entries.count():
                entries.insertItem(index + step, entries.takeItem(index))
                entries.setCurrentRow(index + step)

        row.addWidget(self.control("Move selection up", "up", lambda: move(-1), size=30))
        row.addWidget(self.control("Move selection down", "down", lambda: move(1), size=30))
        row.addWidget(button(self.text("Remove pin"), lambda: entries.takeItem(entries.currentRow()), style="flat"))
        row.addStretch()
        layout.addWidget(controls)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.pins = [entries.item(index).data(Qt.ItemDataRole.UserRole) for index in range(entries.count())]
            self.db.configure("pins", self.pins)
            self.render()

    def first_run(self, layout):
        panel = GlassPanel(self.colors(), bright=True)
        inside = stack(panel, margins=(28, 26, 28, 26), spacing=13)
        inside.addWidget(self.art.widget(size=104))
        title = label(self.text("Make this library yours"), "section")
        title.setWordWrap(True)
        inside.addWidget(title)
        desc = label(self.text("Add audio files or a music folder to start listening. Your files stay where they are."), "muted")
        desc.setWordWrap(True)
        inside.addWidget(desc)
        inside.addWidget(ActionGrid([button(self.text("Add a folder"), self.pick_folder, style="primary"),
                                      button(self.text("Add files"), self.pick_files)], columns=2, compact=True))
        layout.addWidget(panel)

    def hero(self, layout, track, resume):
        panel = GlassPanel(self.colors(), bright=True)
        panel.set_tint(self.art.ambient(track.artwork))
        info = QWidget()
        row = stack(info, horizontal=True, spacing=12)
        edge = max(54, min(self.ui_size(68), 90))
        row.addWidget(self.art.widget(track.artwork, track.album or track.title, edge))
        names = QWidget()
        inside = stack(names, spacing=3)
        inside.addStretch()
        inside.addWidget(ElidedLabel(self.text("CONTINUE LISTENING" if resume else "LATEST ADDITION"), "accent"))
        inside.addWidget(ElidedLabel(track.title if resume else track.album or track.title, "featureTitle"))
        credit = "  ·  ".join(dict.fromkeys(filter(None, (track.credit, track.album if resume else track.year))))
        inside.addWidget(ElidedLabel(credit, "muted"))
        inside.addStretch()
        row.addWidget(names, 1)
        actions = []
        if track.album:
            actions.append(button(self.text("Open album"), lambda: self.open_track_album(track), style="flat"))
        self.resume_panel = panel
        self.feature_play = button(self.text("Play"), lambda: self.play_feature(track, resume), style="primary")
        self.feature_key = track.id if resume else None
        self.update_feature_button()
        actions.append(self.feature_play)
        stack(panel, margins=13).addWidget(AdaptiveRow(info, ActionGrid(actions, columns=2), self.ui_size(290)))
        layout.addWidget(panel)

    def update_feature_button(self):
        feature = getattr(self, "feature_play", None)
        if feature is not None:
            active = self.current and self.current.id == self.feature_key
            if self.resume_panel is not None:
                if self.is_playing or (self.current and not active):
                    self.resume_panel.hide()
                elif self.resume_panel.parentWidget():
                    self.resume_panel.show()
            title = "Pause" if active and self.is_playing else "Resume" if active else "Play"
            feature.setText(self.text(title))
            feature.setAccessibleName(self.text(title))

    def play_feature(self, track, resume):
        if resume and self.current and self.current.id == track.id:
            self.toggle_play()
        else:
            self.play_track(track.id)

    def album_cards(self, layout, albums):
        # Reserve the gutter before sizing artwork. Otherwise a row near the
        # bottom can alternately create and remove a scrollbar on Windows.
        self.active_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        tiles = []
        for name, artist, artwork, count, release in albums:
            credit = artist or self.text("Unknown artist")
            tile = AlbumCard(self.colors())
            tile.setAccessibleName(f"{name} · {credit} · {count}")
            tile.setToolTip(f"{name} · {credit}")
            tile.setCursor(Qt.CursorShape.PointingHandCursor)
            tile.clicked.connect(lambda _checked=False, key=(name, artist, release): self.navigate("Album", key))
            tile.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            inside = stack(tile, margins=(7, 7, 7, 6), spacing=5)
            art = self.art.widget(artwork, name, 64)
            art.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            inside.addWidget(art, 0, Qt.AlignmentFlag.AlignHCenter)
            for value, style in ((name, "strong"), (credit, "muted")):
                title = ElidedLabel(value, style)
                title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                inside.addWidget(title)
            tiles.append((tile, art))
        if tiles:
            layout.addWidget(AlbumGrid(tiles, self.ui_size(self.settings["artwork_size"])))

    def albums_page(self):
        layout = self.scroll_body()
        self.active_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        layout.addWidget(browse.sort_control(self, "Albums"), 0, Qt.AlignmentFlag.AlignLeft)
        count = 24
        results = self.db.albums(count + 1, self.group_page * count, sort=self.sort, editions=True)
        if results:
            if self.album_grid:
                self.album_cards(layout, results[:count])
            else:
                listing = QListWidget()
                listing.setAccessibleName(self.text("Albums"))
                listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
                listing.setIconSize(QSize(34, 34))
                listing.setMinimumHeight(min(8, len(results)) * max(47, self.ui_size(38)) + 2)
                WheelScroll(listing, self.motion_enabled)
                for name, artist, artwork, _, release in results[:count]:
                    title = f"{name} · {artist or self.text('Unknown artist')}"
                    item = QListWidgetItem(self.art.get(artwork, name, 34), title)
                    item.setToolTip(title)
                    item.setData(Qt.ItemDataRole.UserRole, (name, artist, release))
                    listing.addItem(item)
                self.active_collection = listing
                listing.itemActivated.connect(lambda item: self.navigate("Album", item.data(Qt.ItemDataRole.UserRole)))
                layout.addWidget(listing)
            self.pager(layout, len(results) > count)
        else:
            layout.addWidget(label(self.text("No albums in your library."), "muted"))
        layout.addStretch(1)

    def toggle_album_view(self):
        self.album_grid = not self.album_grid
        self.settings["album_grid"] = self.album_grid
        self.save_state()
        self.render()

    def artists_page(self):
        layout = self.scroll_body()
        self.active_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        grid = self.settings.get("artist_grid", True)
        layout.addWidget(browse.sort_control(self, "Artists"), 0, Qt.AlignmentFlag.AlignLeft)
        count = 24
        records = self.db.groups("artist", count + 1, self.group_page * count, with_art=True, sort=self.sort)
        artists = [(value, value or self.text("Unknown artist"), total, art) for value, total, art in records[:count]]
        photos = self.db.setting("artist_photos", {})
        if not artists:
            layout.addWidget(label(self.text("Nothing to show in this collection."), "muted"))
        elif grid:
            tiles = []
            for value, name, total, artwork in artists:
                credit = self.track_count(total)
                tile = AlbumCard(self.colors())
                tile.setAccessibleName(f"{name} · {credit}")
                tile.setToolTip(name)
                tile.setCursor(Qt.CursorShape.PointingHandCursor)
                tile.clicked.connect(lambda _checked=False, key=value: self.navigate("Group", ("artist", key)))
                tile.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                inside = stack(tile, margins=(7, 7, 7, 6), spacing=4)
                cover = self.art.widget(photos.get(value) or artwork, name, size=64, circle=True)
                cover.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                inside.addWidget(cover, 0, Qt.AlignmentFlag.AlignHCenter)
                for text, style in ((name, "trackTitle"), (credit, "tertiary")):
                    caption = ElidedLabel(text, style)
                    caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                    caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    inside.addWidget(caption)
                tiles.append((tile, cover))
            layout.addWidget(AlbumGrid(tiles, self.ui_size(self.settings["artwork_size"])))
        else:
            rows = [(key, name, photos.get(key) or art, total) for key, name, total, art in artists]
            layout.addWidget(self.collection_list("Artists", rows, 10,
                                                  lambda key: self.navigate("Group", ("artist", key)), covers=True))
        self.pager(layout, len(records) > count)
        layout.addStretch(1)

    def toggle_artist_view(self):
        self.settings["artist_grid"] = not self.settings.get("artist_grid", True)
        self.save_state()
        self.render()

    def track_count(self, count):
        return f"{count:,} {self.text('track' if count == 1 else 'tracks')}"

    def collection_list(self, title, rows, visible, activate, *, covers=False):
        listing = QListWidget()
        self.active_collection = listing
        listing.setObjectName("collectionList")
        listing.setItemDelegate(CollectionRow(listing))
        listing.setAccessibleName(self.text(title))
        listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        listing.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        listing.setUniformItemSizes(True)
        WheelScroll(listing, self.motion_enabled)
        edge = min(43, self.ui_size(32))
        row_height = max(edge + 8 if covers else 34, self.ui_size(26))
        for key, name, artwork, count in rows:
            credit = self.track_count(count)
            item = QListWidgetItem(name)
            item.setToolTip(name)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{name} · {credit}")
            item.setSizeHint(QSize(0, row_height))
            listing.addItem(item)
            row = QWidget()
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            line = stack(row, horizontal=True, margins=(10, 0, 12, 0), spacing=9)
            if covers:
                line.addWidget(self.art.widget(artwork, name, edge, circle=title == "Artists"), 0, Qt.AlignmentFlag.AlignVCenter)
            line.addWidget(ElidedLabel(name, "trackTitle"), 1)
            line.addWidget(label(credit, "tertiary"), 0, Qt.AlignmentFlag.AlignRight)
            if covers:
                arrow = label()
                arrow.setPixmap(icon("forward", self.colors()["dim"], 13).pixmap(13, 13))
                line.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)
            listing.setItemWidget(item, row)
        listing.setFixedHeight(min(visible, len(rows)) * row_height + 2)

        def open_item(item):
            if listing.isVisible():
                activate(item.data(Qt.ItemDataRole.UserRole))

        listing.itemActivated.connect(open_item)
        if covers:
            listing.itemClicked.connect(open_item)
        return listing

    def group_page_view(self, layout, view):
        field = {"Genres": "genre", "Folders": "folder"}[view]
        layout.addWidget(browse.sort_control(self, view), 0, Qt.AlignmentFlag.AlignLeft)
        records = self.db.groups(field, PAGE + 1, self.group_page * PAGE, sort=self.sort)
        listing = QListWidget()
        for value, count in records[:PAGE]:
            item = QListWidgetItem(f"{value or self.text('Unknown ' + field)}   ·   {self.track_count(count)}")
            item.setData(Qt.ItemDataRole.UserRole, value)
            listing.addItem(item)
        listing.itemActivated.connect(lambda item: self.navigate("Group", (field, item.data(Qt.ItemDataRole.UserRole))))
        if records:
            self.active_collection = listing
            listing.setMinimumHeight(min(len(records), 12) * 35 + 8)
            layout.addWidget(listing)
            self.pager(layout, len(records) > PAGE)
        else:
            layout.addWidget(label(self.text("Nothing to show in this collection."), "muted"))
        layout.addStretch()

    def pager(self, layout, more):
        if not more and not self.group_page:
            return
        footer = QWidget()
        line = stack(footer, horizontal=True, spacing=5)
        prev = button("Previous page", lambda: self.move_page(-1))
        prev.setEnabled(self.group_page > 0)
        after = button("Next page", lambda: self.move_page(1))
        after.setEnabled(more)
        line.addWidget(prev)
        line.addStretch()
        line.addWidget(label(self.text("Page {page}").format(page=self.group_page + 1), "muted"))
        line.addStretch()
        line.addWidget(after)
        layout.addWidget(footer)

    def move_page(self, offset):
        self.group_page += offset
        self.snapshots.pop(self.selection, None)
        self.render()

    def track_page(self, view, detail):
        layout = self.scroll_body()
        title, subtitle = view, ""
        filters = dict(sort=self.sort)
        albums = []
        if view == "Search":
            title, subtitle = "Search results", self.text("Results for “{query}”").format(query=detail)
            filters["search"] = detail
            if not parse_search(detail)[1]:
                albums = self.db.albums(limit=4, search=detail, sort="title", editions=True)
        elif view == "Album":
            title, subtitle = detail[0] or "Unknown album", detail[1] or "Unknown artist"
            filters["group"] = ("album", detail)
        elif view == "Group":
            title, subtitle = detail[1] or f"Unknown {detail[0]}", detail[0].capitalize()
            filters["group"] = detail
            if detail == ("artist", ""):
                title = self.text("Unknown artist")
            if detail[0] == "artist" and detail[1]:
                albums = self.db.albums(limit=60, sort=self.settings.get("discography_sort", "title"),
                                        artist=detail[1], editions=True, discography=True)
        elif view == "Playlist":
            found = self.db.query("SELECT name,rules,cover,folder FROM playlists WHERE id=?", (detail,))
            title = found[0][0] if found else "Playlist"
            subtitle = "Smart playlist" if found and found[0][1] else "Playlist"
            filters["playlist"] = detail
            filters["search"] = getattr(self, "playlist_filters", {}).get(detail, "")
            if filters["search"]:
                subtitle += " · " + filters["search"]
        elif view in ("Favorites", "Recently played", "Missing", "Duplicates"):
            filters["view"] = view
        reader = lambda offset, limit, count=False, ids=False: self.db.tracks(**filters, offset=offset, limit=limit, count=count, ids=ids)
        samples = reader(0, 12 if view == "Playlist" else 1)
        if view == "Search" and not samples and self.settings.get("nearby_search", False):
            nearby = self.db.nearby_tracks(detail)
            if nearby:
                lookup = self.db.track_map(nearby)
                close = [lookup[key] for key in nearby if key in lookup]

                def reader(offset, limit, count=False, ids=False):
                    if count:
                        return len(close)
                    matches = close[offset:] if limit < 0 else close[offset:offset + limit]
                    return [track.id for track in matches] if ids else matches

                samples = reader(0, 1)
                subtitle = self.text("Similar titles, artists, albums or paths")
        album_detail = view == "Album" and bool(samples)
        artist_detail = view == "Group" and detail[0] == "artist"
        playlist_detail = view == "Playlist" and bool(samples)
        if not (album_detail or artist_detail or playlist_detail or view in LibraryHeader.destinations):
            self.heading(layout, title, subtitle=subtitle)
        if view == "Search" and self.db.fts:
            tolerance = CheckBox(self.text("Include similar matches"))
            tolerance.setChecked(self.settings.get("nearby_search", False))
            tolerance.toggled.connect(self.toggle_nearby_search)
            layout.addWidget(tolerance, 0, Qt.AlignmentFlag.AlignLeft)
        actions = []
        play = button(self.text("Play all"),
                      lambda: self.play_collection(reader(0, -1, ids=True), skip_unavailable_head=view == "Playlist"),
                      style="primary", picture="play", color=self.colors()["on_accent"])
        play.setEnabled(bool(samples) and view != "Missing")
        if view != "Missing" and not (album_detail or artist_detail or playlist_detail):
            actions.append(play)
        if view == "Playlist" and found and not playlist_detail:
            actions.append(button(self.text("Manage playlist"), lambda: self.manage_playlist(detail), picture="more"))
            actions.append(self.control("Find tracks in this playlist", "search", lambda: self.filter_playlist(detail)))
        if (view == "Album" and not album_detail or view == "Group" and detail[0] == "folder"
                or view == "Playlist" and not playlist_detail and found and found[0][1]):
            actions.append(self.pin_control(view, detail, title))
        order = None
        if view not in ("Playlist", "Album", "Missing", "Duplicates"):
            order = browse.sort_control(self, view)
            if not artist_detail:
                actions.insert(0, order)
        if album_detail:
            self.album_detail_page(layout, title, subtitle, samples[0], detail, reader, play)
            return
        if playlist_detail:
            panel = GlassPanel(self.colors(), bright=True)
            panel.set_tint(self.art.ambient(found[0][2] or samples[0].artwork))
            row = stack(panel, horizontal=True, margins=12, spacing=12)
            cover = found[0][2]
            self.playlist_thumb = self.art.widget(cover, title, 70) if cover else self.art.collage(samples, 70)
            row.addWidget(self.playlist_thumb, 0, Qt.AlignmentFlag.AlignTop)
            column = QWidget()
            inside = stack(column, spacing=8)
            inside.addWidget(self.detail_identity(title, self.text(subtitle)))
            inside.addWidget(detail_ui.collection_actions(self, title, reader, play, (
                ("Manage playlist", lambda: self.manage_playlist(detail)),
                ("Find tracks in this playlist", lambda: self.filter_playlist(detail)))))
            row.addWidget(column, 1)
            layout.addWidget(panel)
        if artist_detail:
            self.artist_detail_header(layout, title, samples, albums, play, reader)
            groups = {"Albums": [], "Singles": [], "Appears on": []}
            for name, artist, artwork, count, release, single, _, _ in albums:
                category = ("Appears on" if artist and detail[1] not in artist.split(" · ")
                            else "Singles" if single else "Albums")
                groups[category].append(((name, artist, release), name, artwork, count))
            for category, releases in groups.items():
                if releases:
                    self.heading(layout, category)
                    visible = 2 if self.settings.get("scale", 100) >= 130 else 3
                    layout.addWidget(self.collection_list("Albums", releases, min(visible, len(releases)),
                                                          lambda key: self.navigate("Album", key), covers=True))
            if samples:
                self.heading(layout, "Tracks", control=order)
        elif actions:
            layout.addWidget(ActionGrid(actions, columns=len(actions), compact=True))
        if view == "Favorites":
            detail_ui.favorite_collections(self, layout)
        if view == "Search" and albums:
            self.heading(layout, "Albums")
            self.album_cards(layout, albums)
            self.heading(layout, "Tracks")
        if view == "Playlist" and samples:
            split = QWidget()
            sections = stack(split, horizontal=True, spacing=13)
            track_section = QWidget()
            self.track_table(stack(track_section), reader)
            sections.addWidget(track_section, 1)
            self.playlist_panel = self.playlist_summary(samples, found[0][2] if found else "")
            sections.addWidget(self.playlist_panel, 0, Qt.AlignmentFlag.AlignTop)
            self.fit_playlist(self.center.width())
            layout.addWidget(split, 1)
        else:
            self.track_table(layout, reader, album_view=view == "Album")
        if view == "Search" and not samples:
            suggestion = self.db.suggest_title(detail)
            if suggestion:
                layout.addWidget(button(f"Search for “{suggestion}”", lambda: self.search.setText(suggestion), style="flat"))
        if view == "Search":
            names = self.db.query("SELECT id,name FROM playlists WHERE instr(lower(name),lower(?))>0 ORDER BY name LIMIT 5", (detail,))
            if names:
                self.heading(layout, "Playlists")
                for key, name in names:
                    layout.addWidget(button(name, lambda _checked=False, key=key: self.navigate("Playlist", key), style="nav"))

    def detail_identity(self, title, subtitle):
        details = QWidget()
        text = stack(details, spacing=4)
        for value, style in ((title, "featureTitle"), (subtitle, "trackMeta")):
            if value:
                line = label(value, style)
                line.setWordWrap(True)
                line.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                line.setToolTip(value)
                text.addWidget(line)
        return details

    def fit_playlist(self, width):
        wide = width >= self.ui_size(680)
        self.playlist_panel.setVisible(wide)
        self.playlist_thumb.setVisible(not wide)

    def artist_detail_header(self, layout, title, samples, albums, play, reader):
        panel = GlassPanel(self.colors(), bright=True)
        contents = stack(panel, margins=12, spacing=8)
        identity = QWidget()
        row = stack(identity, horizontal=True, spacing=12)
        name = self.selection[1][1]
        photo = self.db.setting("artist_photos", {}).get(name)
        fallback = next((a[2] for a in albums if a[2]), samples[0].artwork if samples else "")
        banner = self.settings["artist_banners"]
        if banner:
            panel.set_tint(self.art.ambient(photo or fallback))
        row.addWidget(self.art.widget(photo or fallback, title, self.ui_size(88 if banner else 48), circle=True))
        recent = self.db.tracks(group=("artist", name), sort="played", limit=1)
        caption = self.text("Artist")
        if recent and recent[0].last_played:
            caption += "  ·  " + self.text("Last played") + " " + datetime.fromtimestamp(recent[0].last_played / 1_000_000_000).strftime("%x")
        row.addWidget(self.detail_identity(title, caption), 1)
        contents.addWidget(identity)

        def sort_releases(key):
            self.settings["discography_sort"] = key
            self.save_state()
            self.render()

        extra = [("Choose artist photo", lambda: self.choose_cover("artist", name))]
        if name:
            from .commons import find_photo
            extra.append(("Search Wikimedia Commons…", lambda: find_photo(self, name)))
        if photo:
            attribution = self.db.setting("artist_photo_credits", {}).get(name)
            if attribution:
                credit = label(attribution["title"] + " · " + attribution["credit"], "muted")
                credit.setWordWrap(True)
                credit.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                contents.addWidget(credit)
                extra.append(("Photo source and license", lambda: connectivity.open_link(self, attribution["source"])))
            extra.append(("Remove artist photo", lambda: self.apply_cover("artist", name, "")))
        contents.addWidget(detail_ui.collection_actions(self, title, reader, play, extra))
        layout.addWidget(panel)
        if albums:
            releases = ChoiceBox()
            releases.setAccessibleName(self.text("Sort releases"))
            releases.setMinimumContentsLength(14)
            for caption, key in (("Releases by title", "title"), ("Most played releases", "popular"), ("Recently added", "added")):
                releases.addItem(self.text(caption), key)
            releases.setCurrentIndex(max(0, releases.findData(self.settings.get("discography_sort", "title"))))
            releases.currentIndexChanged.connect(lambda: sort_releases(releases.currentData()))
            layout.addWidget(releases, 0, Qt.AlignmentFlag.AlignLeft)

    def album_detail_page(self, layout, title, subtitle, track, detail, reader, play):
        header = QWidget()
        content = stack(header, spacing=6)
        credit = self.text(subtitle) if not detail[1] else subtitle
        content.addWidget(self.detail_identity(title, "  ·  ".join(filter(None, (credit, track.year)))))
        from .lookup import online_menu
        content.addWidget(detail_ui.collection_actions(self, title, reader, play, (
            ("Online lookup", lambda: online_menu(self, header, track, detail)),
            ("Track details", lambda: self.navigate("Track", track.id)))))
        cover = self.art.widget(track.artwork, track.album or track.title, 75, ambient=True)
        page = AlbumDetailLayout(header, cover, self.settings.get("scale", 100), track.genre)
        self.track_table(page.tracks, reader, album_view=True)
        if self.active_table and self.active_table.model().rowCount() <= 5:
            self.active_table.fit_rows()
            if track.artist:
                page.tracks.addWidget(button(track.credit, lambda: self.navigate("Group", ("artist", track.artist.split(" · ")[0])),
                                             style="nav", picture="artist", color=self.colors()["accent"]))
            page.tracks.addStretch()
        layout.addWidget(page, 1)

    def playlist_summary(self, tracks, cover):
        panel = GlassPanel(self.colors(), bright=True, vertical=True)
        panel.setFixedWidth(194)
        first = tracks[0]
        inside = stack(panel, margins=(12, 12, 12, 13), spacing=9)
        picture = self.art.widget(cover, size=168) if cover else self.art.collage(tracks, 168)
        inside.addWidget(picture, 0, Qt.AlignmentFlag.AlignHCenter)
        artists = list(dict.fromkeys((track.artist, track.credit) for track in tracks if track.artist))[:4]
        if artists:
            inside.addWidget(label(self.text("FEATURED ARTISTS"), "caption"))
            for identity, credit in artists:
                inside.addWidget(button(credit, lambda _checked=False, identity=identity: self.navigate("Group", ("artist", identity)),
                                        style="nav", picture="artist", color=self.colors()["dim"]))
        return panel

    def detail_hero(self, layout, title, subtitle, category, track):
        panel = GlassPanel(self.colors(), radius=RADIUS_XL, bright=True)
        panel.set_tint(self.art.ambient(track.artwork))
        cover = self.art.widget(track.artwork, track.album or track.title, min(188, self.ui_size(146)), ambient=True)
        column = QWidget()
        content = stack(column, spacing=7)
        content.addStretch()
        content.addWidget(label(self.text(category), "accent"))
        for value, role in ((title, "heroTitle"), (subtitle, "muted")):
            line = label(value, role)
            line.setWordWrap(True)
            line.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            line.setToolTip(value)
            content.addWidget(line)
        stack(panel, margins=12).addWidget(AdaptiveRow(column, cover, self.ui_size(380), gap=12))
        layout.addWidget(panel)
        return content

    def song_page(self, layout, key):
        track = self.db.track(key)
        if track is None:
            self.heading(layout, "Track unavailable")
            layout.addStretch()
            return
        if track.live:
            self.heading(layout, track.title, subtitle="Live Internet radio")
            layout.addWidget(button(self.text("Play"), lambda: self.play_track(track.id), style="primary"))
            layout.addWidget(button(self.text("Edit station…"), lambda: self.edit_station_address(track), style="flat"))
            layout.addWidget(button(self.text("Rate track"), lambda: self.rate_track(track), style="flat"))
            layout.addWidget(button(self.text("Save station"), lambda: self.save_radio_station(track.id), style="flat"))
            layout.addStretch()
            return
        files = "  ·  ".join(value for value in (track.credit, track.album, track.year, clock(track.duration),
                                                  track.server_name) if value)
        hero = self.detail_hero(layout, track.title, files, "TRACK", track)
        actions = []
        self.feature_play = button(self.text("Play"), lambda: self.play_track_detail(track), style="primary")
        self.feature_key = track.id
        self.update_feature_button()
        self.feature_play.setEnabled(not track.missing)
        actions.append(self.feature_play)
        enqueue = self.control("Play next", "next", lambda: self.enqueue([track.id], True))
        enqueue.setEnabled(not track.missing)
        actions.append(enqueue)
        actions.append(self.control("Playback queue", "queue", lambda: self.show_inspector("Queue")))
        favorite = self.control("Remove from favorites" if track.favorite else "Add to favorites",
                                "heart-filled" if track.favorite else "heart",
                                lambda: self.toggle_favorite(track.id), active=bool(track.favorite))
        chosen(favorite, bool(track.favorite))
        actions.append(favorite)
        if track.album and (not track.server_id or track.remote_album):
            actions.append(button(self.text("Open album"), lambda: self.open_track_album(track), style="flat"))
        hero.addWidget(ActionGrid(actions, columns=len(actions), compact=True))
        if track.missing:
            self.recovery_controls(hero, track)
        if track.server_id:
            self.server_controls(hero, track, lookup=True)
        else:
            hero.addWidget(self.online_lookup_button(track), 0, Qt.AlignmentFlag.AlignLeft)
        hero.addStretch()

        self.heading(layout, "Lyrics", "Attach lyrics file…", lambda: self.attach_lyrics(track))
        lyrics = self.track_lyrics(track)
        if lyrics:
            layout.addWidget(button(self.text("Immersive lyrics"), lambda: detail_ui.immersive(self, track, lyrics),
                                    style="flat"), 0, Qt.AlignmentFlag.AlignLeft)
            listing = LyricsView(lyrics, self.motion_enabled)
            listing.setAccessibleName(self.text("Lyrics"))
            listing.setMinimumHeight(min(8, len(lyrics)) * (listing.fontMetrics().height() + 16) + 6)
            self.page_lyrics = listing
            if not track.missing:
                listing.itemActivated.connect(lambda item: self.seek_track_detail(track, item.data(Qt.ItemDataRole.UserRole)))
            layout.addWidget(listing)
        else:
            layout.addWidget(label(self.text("No local lyrics for this track."), "muted"))
            if track.server_id:
                from .lookup import lookup

                layout.addWidget(button(self.text("Find lyrics…"), lambda: lookup(self, track, None, "lyrics"), style="flat"),
                                 0, Qt.AlignmentFlag.AlignLeft)

        credits = [(k, v) for k, v in (("Artist", track.artist), ("Album artist", track.album_artist),
                   ("Album", track.album), ("Year", track.year)) if v]
        if credits:
            credit_panel = GlassPanel(self.colors())
            lines = stack(credit_panel, margins=12, spacing=8)
            for key, value in credits:
                line = label(self.text(key) + "  ·  " + value, "strong")
                line.setTextFormat(Qt.TextFormat.PlainText)
                line.setWordWrap(True)
                lines.addWidget(line)
            detail_ui.disclosure(self, layout, "Credits", credit_panel)
        format_label = "Catalog format" if track.server_id else "Format"
        details = [(name, value) for name, value in (
            ("Bitrate", f"{track.bitrate // 1000} kbps" if track.bitrate else ""),
            (format_label, track.codec), ("Sample rate", f"{track.rate / 1000:g} kHz" if track.rate else ""),
            ("Bit depth", f"{track.depth}-bit" if track.depth else ""), ("Channels", str(track.channels) if track.channels else ""),
            ("Genre", track.genre), ("Rating", f"{track.rating} / 5" if track.rating else ""),
        ) if value]
        if track.server_id:
            extra = self.db.stream_metadata(track.id)
            for key, caption in (("title", "Title"), ("artist", "Artist"), ("album", "Album"),
                                 ("album_artist", "Album artist"), ("year", "Year")):
                if extra.get(key):
                    details.append(("MusicBrainz · " + self.text(caption), extra[key]))
        panel = GlassPanel(self.colors())
        summary = stack(panel, margins=(15, 12, 15, 12), spacing=10)
        fields = []
        for name, value in details:
            field = QWidget()
            lines = stack(field, spacing=3)
            lines.addWidget(label(self.text(name), "caption"))
            lines.addWidget(ElidedLabel(value, "strong"))
            fields.append(field)
        if fields:
            summary.addWidget(ActionGrid(fields))
        path = label(track.server_name if track.server_id else track.path, "mono")
        path.setTextFormat(Qt.TextFormat.PlainText)
        path.setToolTip(track.server_name if track.server_id else track.path)
        path.setWordWrap(True)
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        summary.addWidget(path)
        summary.addWidget(button(self.text("Rate track"), lambda: self.rate_track(track), style="flat"))
        detail_ui.disclosure(self, layout, "Music server track" if track.server_id else "File details", panel)
        layout.addStretch()

    def play_track_detail(self, track):
        if self.current and self.current.id == track.id:
            self.toggle_play()
        else:
            self.play_track(track.id)

    def online_lookup_button(self, track, album=None):
        from .lookup import online_menu

        action = button(self.text("Online lookup"), lambda: online_menu(self, action, track, album), style="flat")
        return action

    def track_lyrics(self, track):
        return selected_lyrics(self.db, track)[1]

    def lyric_options(self, track):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.text("Lyrics source and timing"))
        layout = stack(dialog, margins=14, spacing=8)
        choice = ChoiceBox()
        attached, saved = self.db.lyrics_for(track.id)
        rows = self.db.query("SELECT lyrics_choice,lyrics_shift,lyrics_provider FROM online_details WHERE track=?",
                             (track.id,))
        source, shift, provider = rows[0] if rows else ("", 0, "")
        choice.addItem(self.text("Automatic"), "")
        if attached:
            choice.addItem(self.text("Attached file"), "attachment")
        if not track.streamed:
            choice.addItem(self.text("Embedded or sidecar"), "local")
        if saved:
            choice.addItem(self.text(provider or "Saved lyrics"), "saved")
        choice.setCurrentIndex(max(0, choice.findData(source)))
        layout.addWidget(choice)
        field = NumberField()
        field.setRange(-60000, 60000)
        field.setSingleStep(100)
        field.setSuffix(" ms")
        field.setValue(shift)
        layout.addWidget(label(self.text("Positive values show lines later."), "muted"))
        layout.addWidget(field)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.db.choose_lyrics(track.id, choice.currentData(), field.value())
            if self.current and self.current.id == track.id:
                self.lyrics = self.track_lyrics(self.current)
                self.update_inspector()
                if self.selection == ("Track", track.id):
                    self.render()
        dialog.deleteLater()

    def attach_lyrics(self, track):
        path, _ = QFileDialog.getOpenFileName(self, self.text("Attach lyrics file…"), "", "Lyrics (*.lrc *.txt)")
        if not path:
            return

        def read(stop, _):
            words = read_lyrics_file(path)
            if stop():
                return False
            self.db.attach_lyrics(track.id, words)
            return True

        def finished(saved):
            if saved:
                if self.current and self.current.id == track.id:
                    self.lyrics = self.track_lyrics(self.current)
                    self.update_inspector()
                if self.selection == ("Track", track.id):
                    self.render()
                self.notify("Lyrics attached to the library track.")

        self.run_library_job(read, "Reading lyrics file…", finished)

    def seek_track_detail(self, track, position):
        if position is None:
            return
        if self.current and self.current.id == track.id:
            self.seek(position)
        else:
            self.play_track(track.id, offset=position)

    def change_sort(self, sort):
        self.sort = sort
        views = dict(self.settings.get("views", {}))
        name = self.selection[0]
        self.group_page = 0
        self.list_positions.pop(self.selection, None)
        views[name] = dict(views.get(name, {}), sort=sort)
        self.settings["views"] = views
        self.save_state()
        self.snapshots.pop(self.selection, None)
        self.render()

    def toggle_nearby_search(self, enabled):
        self.settings["nearby_search"] = enabled
        self.save_state()
        self.render()

    def track_table(self, layout, reader, limit=None, *, album_view=False):
        model = TrackModel(reader, self.art, self.colors(), limit=limit, active=self.current.id if self.current else None,
                           translate=self.text, album_view=album_view, text_scale=self.settings.get("scale", 100))
        if not model.rowCount():
            hint = label(self.text("No matching tracks." if self.selection[0] == "Search" else "No tracks to show."), "muted")
            layout.addWidget(hint)
            if limit is None:
                layout.addStretch()
            return
        simple = self.selection[0] in ("Songs", "Favorites") and self.preference("list")
        if simple:
            model.list_mode = True
            model.show_track_credit = False
        widget = table(model, simple or self.settings.get("density") == "Compact")
        if simple:
            widget.horizontalHeader().hide()
        model.setParent(widget)
        layout.addWidget(widget, 0 if limit else 1)
        if limit:
            widget.fit_rows()
            widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        else:
            self.active_table = widget
            widget.ensurePolished()
            widget.setMinimumHeight(widget.horizontalHeader().sizeHint().height() +
                                    min(3, model.rowCount()) * widget.verticalHeader().defaultSectionSize() + 2)
            WheelScroll(widget, self.motion_enabled)
        widget.activated.connect(lambda index: self.play_table_track(model, index.row()))
        widget.transport_enabled = True
        widget.set_playing(self.is_playing)
        widget.transport_requested.connect(lambda row: self.play_table_track(model, row, toggle=True))
        widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        widget.customContextMenuRequested.connect(lambda point: self.track_menu(widget, model, point))

    def play_table_track(self, model, row, *, toggle=False):
        track = model.track_at(row)
        if track is None:
            return
        if track.missing:
            self.navigate("Track", track.id)
            return
        if toggle and self.current and self.current.id == track.id:
            self.toggle_play()
        else:
            self.play_track(track.id)

    def track_menu(self, widget, model, point=None, *, anchor=None):
        index = widget.currentIndex() if anchor is not None else widget.indexAt(point)
        if not index.isValid():
            return
        track = model.track_at(index.row())
        if track is None:
            return
        rows = sorted(i.row() for i in widget.selectionModel().selectedRows())
        selected = [item for row in rows if (item := model.track_at(row)) is not None]
        if track not in selected:
            selected = [track]
        ids = [item.id for item in selected]
        menu = PlayerMenu(self)
        self.recovery_actions(menu, track)
        menu.addAction(self.text("Play"), lambda: self.play_track(track.id)).setEnabled(
            not track.missing)
        menu.addAction(self.text("Track details"), lambda: self.navigate("Track", track.id))
        menu.addAction(self.text("Rate track…"), lambda: self.rate_track(track))
        if track.live:
            menu.addAction(self.text("Edit station…"), lambda: self.edit_station_address(track))
            menu.addAction(self.text("Remove from saved stations"), lambda: self.unsave_station(track.id))
        else:
            menu.addAction(self.text("Choose track artwork…"), lambda: self.choose_cover("tracks", track.id))
            menu.addAction(self.text("Restore original artwork"), lambda: self.apply_cover("tracks", track.id, ""))
        if any(not item.live for item in selected):
            menu.addAction(self.text("Play next"), lambda: self.enqueue(ids, True))
            menu.addAction(self.text("Add to queue"), lambda: self.enqueue(ids))
        menu.addSeparator()
        menu.addAction(self.text("Remove favorite" if track.favorite else "Add to favorites"),
                       lambda: self.toggle_favorite(track.id))
        playlists = menu.addMenu(self.text("Add to playlist"))
        for pid, name in self.db.query("SELECT id,name FROM playlists WHERE rules IS NULL ORDER BY name COLLATE NOCASE"):
            playlists.addAction(name, lambda pid=pid: self.add_to_playlist(pid, ids))
        playlists.addAction(self.text("New playlist…"), lambda: self.create_playlist(ids=ids))
        if not any(item.streamed for item in selected):
            tools = menu.addMenu(self.text("Tools"))
            tools.addAction(self.text("Edit file tags…"), lambda: self.edit_tags(selected))
            convert = tools.addAction(self.text("Convert audio…"), lambda: self.convert_audio(selected))
            convert.setEnabled(all(not (item.missing or item.cue_path) for item in selected))
            if self.maintenance:
                tools.addAction(self.text("Cancel library work"), self.cancel_library_work)
            gain_menu = menu.addMenu("ReplayGain")
            gain_menu.setEnabled(AudioEngine.supports("rganalysis") and not track.missing)
            gain_menu.addAction(self.text("Analyze selected tracks"), lambda: self.scan_gain(selected))
            album_action = gain_menu.addAction(self.text("Analyze this album"), lambda: self.scan_album_gain(track))
            album_action.setEnabled(bool(track.album))
            gain_menu.addAction(self.text("Preview writing ReplayGain tags…"), lambda: self.preview_gain_tags(selected))
            menu.addAction(self.text("Open containing folder"), lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(track.path).parent))))
        menu.exec(anchor if anchor is not None else widget.viewport().mapToGlobal(point))

    def history_page(self, layout):
        size = 75
        events = self.db.history_events(self.group_page * size, size + 1)
        clear = button(self.text("Clear history…"), self.clear_listening_history, style="flat")
        clear.setEnabled(bool(events))
        self.heading(layout, "Listening history", subtitle="Each play recorded on this device", control=clear)
        if not events:
            layout.addWidget(label(self.text("Played tracks will appear here."), "muted"))
        else:
            listing = QListWidget()
            listing.setAccessibleName(self.text("Listening events, newest first"))
            listing.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            WheelScroll(listing, self.motion_enabled)
            for event_id, track, occurred in events[:size]:
                timestamp = datetime.fromtimestamp(occurred / 1_000_000_000).strftime("%Y-%m-%d  %H:%M")
                item = QListWidgetItem(f"{track.title}  ·  {track.credit}  ·  {timestamp}")
                item.setToolTip(item.text())
                item.setData(Qt.ItemDataRole.UserRole, (event_id, track.id))
                listing.addItem(item)
            listing.itemActivated.connect(lambda item: self.navigate("Track", item.data(Qt.ItemDataRole.UserRole)[1]))
            listing.setMinimumHeight(min(10, len(events)) * 36)
            layout.addWidget(listing)
            remove = button(self.text("Remove selected plays"), lambda: self.remove_listening_plays(listing), style="flat")
            remove.setEnabled(False)
            listing.itemSelectionChanged.connect(lambda: remove.setEnabled(bool(listing.selectedItems())))
            layout.addWidget(remove, 0, Qt.AlignmentFlag.AlignLeft)
            self.pager(layout, len(events) > size)
        layout.addStretch()

    def configure_listenbrainz(self, parent):
        if self.listenbrainz is None:
            from .listenbrainz_ui import ListenSync

            self.listenbrainz = ListenSync(self)
        self.listenbrainz.settings(parent)

    def remove_listening_plays(self, listing):
        self.db.remove_history_events(item.data(Qt.ItemDataRole.UserRole)[0] for item in listing.selectedItems())
        if self.group_page and not self.db.history_events(self.group_page * 75, 1):
            self.group_page -= 1
        self.render()

    def clear_listening_history(self):
        decision = QMessageBox.question(self, self.text("Clear listening history"),
                                        self.text("Delete all listening history and reset play counts on this device?"),
                                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                        QMessageBox.StandardButton.Cancel)
        if decision == QMessageBox.StandardButton.Yes:
            def finish(_):
                if self.selection[0] in ("Listening history", "Recently played", "Home"):
                    self.group_page = 0
                    self.render()
                self.notify("Listening history cleared.")

            self.run_library_job(lambda _stopped, _progress: self.db.clear_history(), "Clearing listening history…", finish)

    def rate_track(self, track):
        value, accepted = QInputDialog.getInt(self, self.text("Rate track"), self.text("Rating (0 clears it)"), track.rating, 0, 5)
        if accepted:
            self.db.rate(track.id, value)
            self.reload_current()
            self.capture_page()
            self.render()

    def choose_cover(self, table, key):
        filename, _ = QFileDialog.getOpenFileName(self, self.text("Choose artwork"), "", self.text("Images (*.jpg *.jpeg *.png *.webp *.bmp)"))
        if filename:
            try:
                reader = QImageReader(filename)
                size = reader.size()
                if not reader.canRead() or not size.isValid() or max(size.width(), size.height()) > 12000:
                    raise ValueError("Choose a readable image under 12,000 pixels per side.")
                self.apply_cover(table, key, self.db.cache_artwork(filename))
            except (OSError, ValueError) as error:
                self.notify(str(error))

    def apply_cover(self, table, key, art, *, attribution=None):
        if table == "artist":
            photos = self.db.setting("artist_photos", {})
            if art:
                photos[key] = art
            else:
                photos.pop(key, None)
            credits = self.db.setting("artist_photo_credits", {})
            if attribution:
                credits[key] = attribution
            else:
                credits.pop(key, None)
            self.db.configure("artist_photo_credits", credits)
            self.db.configure("artist_photos", photos)
            self.render()
            return
        sql = "UPDATE tracks SET custom_artwork=? WHERE id=?" if table == "tracks" else "UPDATE playlists SET cover=? WHERE id=?"
        self.db.write(sql, (art, key))
        self.reload_current()
        self.capture_page()
        self.render()

    def filter_playlist(self, key):
        filters = getattr(self, "playlist_filters", {})
        value, accepted = QInputDialog.getText(self, self.text("Search this playlist"), self.text("Title, artist, or search filters"),
                                               text=filters.get(key, ""))
        if accepted:
            filters[key] = value.strip()
            self.playlist_filters = filters
            self.snapshots.pop(("Playlist", key), None)
            self.render()

    def transport(self):
        frame = GlassPanel(self.colors(), radius=RADIUS_TRANSPORT, bright=True, floating=True, opacity=204)
        self.transport_panel = frame
        row = QGridLayout(frame)
        row.setContentsMargins(14, 7, 14, 11)
        row.setSpacing(6)
        self.transport_grid = row
        self.transport_mode = None
        self.transport_top = QWidget(frame)
        self.transport_bottom = QWidget(frame)
        for band in (self.transport_top, self.transport_bottom):
            stack(band, horizontal=True, spacing=6)
            band.hide()

        playback_row = QWidget()
        playback_buttons = stack(playback_row, horizontal=True, spacing=2)
        self.previous_button = self.control("Previous track", "prev", self.previous, size=27)
        self.play_button = self.control("Play or pause", "play", self.toggle_play, style="round", size=40)
        self.next_button = self.control("Next track", "next", self.next, size=27)
        self.shuffle_button = self.control("Shuffle", "shuffle", self.toggle_shuffle, size=27)
        self.repeat_button = self.control("Repeat", "repeat", self.toggle_repeat, size=27)
        for toggle in (self.shuffle_button, self.repeat_button):
            toggle.setProperty("transportToggle", True)
        for entry in (self.previous_button, self.play_button, self.next_button, self.shuffle_button, self.repeat_button):
            playback_buttons.addWidget(entry, 0, Qt.AlignmentFlag.AlignVCenter)
        self.player_controls = playback_row
        timeline = QWidget()
        timeline_row = stack(timeline, horizontal=True, spacing=5)
        self.elapsed = label("0:00", "mono")
        self.elapsed.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        timeline_row.addWidget(self.elapsed)
        self.seekbar = TransportSlider(self.colors(), timeline=True, motion_enabled=self.motion_enabled)
        self.seekbar.setAccessibleName(self.text("Playback position"))
        self.seekbar.setAccessibleDescription(self.text("Use the arrow keys to seek by five seconds."))
        self.seekbar.setFixedHeight(max(34, self.ui_size(34)))
        self.seekbar.setTracking(False)
        self.seekbar.setPageStep(5000)
        self.seekbar.setSingleStep(5000)
        self.seekbar.setRange(0, 0)
        self.seekbar.set_peaks(self.waveforms.peaks if self.settings.get("waveform", True) else ())
        self.seekbar.sliderMoved.connect(self.show_position)
        self.seekbar.valueChanged.connect(self.seek)
        timeline_row.addWidget(self.seekbar, 1)
        self.remaining = label("−0:00", "mono")
        self.remaining.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        timeline_row.addWidget(self.remaining)
        self.player_timeline = timeline

        identity = QWidget()
        identity_row = stack(identity, horizontal=True, spacing=8)
        self.track_icon = self.art.widget(size=min(55, self.ui_size(46)))
        identity_row.addWidget(self.track_icon)
        titles = self.transport_spectrum = Spectrum(self.colors()["tint"], self.colors()["line"], mirrored=True, motion_enabled=self.motion_enabled)
        flow = stack(titles, margins=(3, 0, 3, 0), spacing=1)
        flow.addStretch()
        self.song_title = button("", self.open_current_details, style="trackLink")
        self.song_credit = ElidedLabel("", "trackMeta")
        for title in (self.song_title, self.song_credit):
            title.setMinimumWidth(0)
            title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            flow.addWidget(title)
        flow.addStretch()
        identity_row.addWidget(titles, 1)
        self.favorite = self.control("Favorite", "heart", lambda: self.toggle_favorite(self.current.id) if self.current else None)
        identity_row.addWidget(self.favorite)
        identity.setMinimumWidth(min(135, self.ui_size(112)))
        self.player_identity = identity

        extra = QWidget()
        extra_row = stack(extra, horizontal=True, spacing=3)
        extra_row.addStretch(1)
        self.format_button = button(self.text("Audio"), lambda: self.show_inspector("Playing"), style="flat")
        self.format_button.setProperty("readout", True)
        self.format_button.setToolTip(self.text("Source format and signal path"))
        extra_row.addWidget(self.format_button)
        extra_row.addWidget(self.control("Playback queue", "queue", lambda: self.show_inspector("Queue"), size=29))
        extra_row.addWidget(self.control("Lyrics", "lyrics", lambda: self.show_inspector("Lyrics"), size=29))
        self.equalizer_button = self.control("Equalizer", "equalizer", self.toggle_equalizer, size=29)
        self.output_button = self.control("Choose output device", "device", self.output_menu, size=29)
        extra_row.addWidget(self.equalizer_button, 0, Qt.AlignmentFlag.AlignVCenter)
        extra_row.addWidget(self.output_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.volume_controls = QWidget()
        volume_row = stack(self.volume_controls, horizontal=True, spacing=4)
        self.volume_button = self.control("Mute or unmute", "volume", self.toggle_mute, size=29)
        volume_row.addWidget(self.volume_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.volume_bar = TransportSlider(self.colors())
        self.volume_bar.setRange(0, 100)
        self.volume_bar.setValue(self.volume)
        self.volume_bar.setSingleStep(2)
        self.volume_bar.setPageStep(10)
        self.volume_bar.setAccessibleName(self.text("Volume"))
        self.volume_bar.setFixedWidth(min(108, self.ui_size(82)))
        self.volume_bar.setFixedHeight(max(24, self.ui_size(24)))
        self.volume_bar.valueChanged.connect(self.change_volume)
        volume_row.addWidget(self.volume_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        self.volume_readout = label("", "mono")
        self.volume_readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        volume_row.addWidget(self.volume_readout, 0, Qt.AlignmentFlag.AlignVCenter)
        extra_row.addWidget(self.volume_controls, 0, Qt.AlignmentFlag.AlignVCenter)
        self.player_tools = extra
        self.player_extras = [extra_row.itemAt(i).widget() for i in range(1, extra_row.count())]
        self.player_more = self.control("More player controls", "more", self.player_menu)
        extra_row.addWidget(self.player_more)
        self.fullscreen_button = self.control("Enter or leave full-screen player", "full", self.toggle_fullscreen, size=29)
        extra_row.addWidget(self.fullscreen_button)
        self.update_transport_layout()
        return frame

    def update_transport_layout(self):
        play_edge = 40 if self.width() < 600 or self.height() < 485 else PLAY_EDGE
        if self.play_button.width() != play_edge:
            self.play_button.setFixedSize(play_edge, play_edge)
        compact = self.width() < max(940, self.ui_size(1000))
        narrow = self.width() < max(590, self.ui_size(675))
        tight = self.width() < max(510, self.ui_size(340))
        if (compact, narrow, tight) != self.transport_mode:
            self.transport_mode = (compact, narrow, tight)
            row = self.transport_grid
            groups = (self.player_controls, self.player_timeline, self.player_identity, self.player_tools)
            bands = (self.transport_top, self.transport_bottom)
            for group in (*groups, *bands):
                row.removeWidget(group)
                for band in bands:
                    band.layout().removeWidget(group)
            if compact:
                for pos, band in enumerate(bands):
                    row.addWidget(band, pos, 0, 1, 4)
                    band.layout().addWidget(groups[2 * pos], int(pos == 1))
                    band.layout().addWidget(groups[2 * pos + 1], int(pos == 0))
            else:
                for column, group in enumerate(groups):
                    row.addWidget(group, 0, column, Qt.AlignmentFlag.AlignVCenter)
            for band in bands:
                band.setVisible(compact)
            for column, weight in enumerate((0, 4, 2, 0)):
                row.setColumnStretch(column, weight)
            for entry in self.player_extras:
                if entry not in (self.format_button, self.equalizer_button, self.output_button, self.volume_controls):
                    entry.setVisible(not narrow)
            self.format_button.setVisible(bool(self.current) and not narrow)
            self.player_more.setVisible(narrow)
            self.volume_bar.setFixedWidth(min(44, self.ui_size(50)) if tight else min(108, self.ui_size(58 if narrow else 82)))
            self.player_identity.setMinimumWidth(min(115 if tight else 135, self.ui_size(112)))
            self.track_icon.set_square(min(34, self.ui_size(38)) if tight else min(55, self.ui_size(46)))
            for control, edge in ((self.favorite, 32), (self.equalizer_button, 29), (self.output_button, 29),
                                  (self.volume_button, 29), (self.player_more, 32), (self.fullscreen_button, 29)):
                size = min(self.ui_size(edge), 29 if tight else round(edge * 1.20))
                control.setFixedSize(size, size)

    def player_menu(self):
        menu = PlayerMenu(self)
        menu.addAction(self.text("Now playing"), lambda: self.show_inspector("Playing"))
        menu.addAction(self.text("Queue"), lambda: self.show_inspector("Queue"))
        menu.addAction(self.text("Lyrics"), lambda: self.show_inspector("Lyrics"))
        menu.addAction(self.text("Focus view"), lambda: self.set_mode("Focus"))
        menu.addSeparator()
        menu.addAction(self.text("Quit Stoctave"), self.quit_player)
        menu.exec(self.player_more.mapToGlobal(self.player_more.rect().bottomLeft()))

    def open_current_details(self):
        if self.current:
            if self.mode:
                self.set_mode("")
            if self.current.live:
                self.show_inspector("Playing")
            else:
                self.navigate("Track", self.current.id)

    def update_transport(self):
        track = self.current
        colors = self.colors()
        dim = colors["dim"]
        accent = colors["accent"]
        self.song_title.setText(track.title if track else self.text("Nothing playing"))
        self.song_title.setToolTip(self.text("Open track details") if track else "")
        self.song_title.setEnabled(bool(track))
        self.song_title.setAccessibleName(f"{self.text('Open track details')}: {track.title}" if track else self.text("Nothing playing"))
        artist = (track.artist or self.text("Unknown artist")) if track else self.text("Choose a track from your library")
        if track and track.live:
            artist = " · ".join(filter(None, (self.text("Live"), *self.radio_now)))
        if track and track.server_name:
            artist = f"{artist} · {track.server_name}"
        self.song_credit.set_full_text(artist)
        self.song_credit.setToolTip(artist if track else "")
        self.track_icon.set_cover(track.artwork if track else "", (track.album or track.title) if track else "")
        self.transport_panel.set_tint(colors["tint"])
        self.favorite.setEnabled(bool(track))
        favorite = bool(track and track.favorite)
        self.favorite.setIcon(icon("heart-filled" if favorite else "heart", accent if favorite else dim))
        favorite_action = self.text("Remove from favorites" if favorite else "Add to favorites")
        self.favorite.setAccessibleName(favorite_action)
        self.favorite.setToolTip(favorite_action)
        chosen(self.favorite, favorite)
        self.play_button.setEnabled(bool(track or self.queue.upcoming or self.db.query("SELECT 1 FROM tracks WHERE missing=0 LIMIT 1")))
        self.update_play_state()
        self.previous_button.setEnabled(bool(track))
        self.next_button.setEnabled(self.queue.peek(automatic=False) is not None)
        self.repeat_button.setEnabled(bool(track))
        self.shuffle_button.setIcon(icon("shuffle", accent if self.queue.shuffled else dim))
        mark = "repeat-one" if self.queue.repeat == 2 else "repeat"
        self.repeat_button.setIcon(icon(mark, accent if self.queue.repeat else dim))
        self.repeat_button.setToolTip(self.text(("Repeat off", "Repeat queue", "Repeat track")[self.queue.repeat]))
        self.repeat_button.setAccessibleName(self.repeat_button.toolTip())
        self.update_volume_display()
        self.update_spectrum(self.levels if self.is_playing else ())
        chosen(self.shuffle_button, self.queue.shuffled)
        chosen(self.repeat_button, self.queue.repeat > 0)
        format_name = track.codec if track and track.codec else self.text("Audio")
        if track and track.streamed:
            format_name = self.text("Live" if track.live else "Stream")
        self.format_button.setText(format_name)
        self.format_button.setVisible(bool(track) and not self.transport_mode[1])
        with QSignalBlocker(self.seekbar):
            if self.seek_track != (track.id if track else None):
                self.seek_track = track.id if track else None
                self.seekbar.setSliderDown(False)
            self.seekbar.setRange(0, min(track.duration, 2_147_483_647) if track else 0)
            self.seekbar.setEnabled(self.can_seek())
        maximum = self.text("Live") if track and track.live else clock(track.duration if track else 0)
        for readout in (self.elapsed, self.remaining):
            readout.ensurePolished()
            readout.setFixedWidth(readout.fontMetrics().horizontalAdvance("−" + maximum) + 2)
        self.waveforms.select(track if track and not track.live and self.settings.get("waveform", True) else None)
        self.refresh_clock()
        self.sync_windows_media(force=True)
        if self.mpris:
            self.mpris.sync()
        self.sync_windows_taskbar()
        for model in self.page.findChildren(TrackModel):
            model.set_active(track.id if track else None)

    def update_play_state(self):
        ink = self.colors()["on_accent" if self.play_button.isEnabled() else "dim"]
        self.play_button.setIcon(icon("pause" if self.is_playing else "play", ink))
        self.play_button.setAccessibleName(self.text("Pause" if self.is_playing else "Play"))
        self.play_button.setToolTip(self.play_button.accessibleName())
        for model in self.page.findChildren(TrackModel):
            widget = model.parent()
            if widget is not None:
                widget.set_playing(self.is_playing)
        self.update_feature_button()
        if (self.selection[0] == "Home" and self.current and not self.current.live and not self.is_playing
                and getattr(self, "feature_key", None) != self.current.id
                and "Continue listening" not in self.settings.get("hidden_shelves", [])):
            QTimer.singleShot(0, self, self.refresh_resume)

    def refresh_resume(self):
        if not self.closing and self.selection[0] == "Home" and not self.is_playing and self.current:
            self.render()

    def remember_panels(self):
        if not self.compact_window() and self.rail.isVisible() and self.inspector.isVisible():
            self.desktop_sizes = self.split.sizes()
            self.settings["panels"] = self.desktop_sizes

    def update_sidebars(self):
        narrow = self.width() < max(600, self.ui_size(560))
        icons = (not narrow and self.width() < max(900, self.ui_size(840))
                 and self.compact_pane is None and self.sidebar_visible)
        state = (narrow, icons, self.compact_window(), self.width() < self.ui_size(730), self.compact_pane,
                 self.sidebar_visible, self.inspect_visible, self.ui_size(171))
        if self.sidebar_state == state:
            self.update_search_toolbar()
            return
        self.sidebar_state = state
        restore = getattr(self, "was_compact", False) and not self.compact_window()
        self.was_compact = self.compact_window()
        rail_changed = self.icon_rail != icons
        if rail_changed:
            self.icon_rail = icons
            self.rail_layout.setContentsMargins(*(8, 10, 8, 10) if icons else (15, 15, 15, 14))
            self.wordmark.setVisible(not icons)
            self.settings_entry.setText("" if icons else self.text("Settings"))
            self.settings_entry.setStyleSheet("padding: 8px 0; text-align: center" if icons else "")
            playlists = self.nav_signature[-1] if self.nav_signature else None
            self.sidebar(playlists)
        self.rail.setMinimumWidth(76 if icons else self.ui_size(171))
        navigation_only = narrow and self.compact_pane == "navigation"
        self.rail.setMaximumWidth(16_777_215 if navigation_only else 76 if icons else 390)
        self.close_navigation.setVisible(navigation_only)
        if not self.compact_window():
            self.inspector.setMaximumWidth(400)
            self.center.show()
            self.rail.setVisible(self.sidebar_visible)
            self.inspector.setVisible(self.inspect_visible)
            if restore:
                self.split.setSizes(self.desktop_sizes)
            self.compact_pane = None
            self.update_toolbar()
            return
        default_rail = not narrow and self.sidebar_visible
        self.rail.setVisible(self.compact_pane == "navigation" or self.compact_pane is None and default_rail)
        self.inspector.setVisible(self.compact_pane == "inspector")
        inspector_only = self.compact_pane == "inspector" and self.width() < self.ui_size(730)
        self.inspector.setMaximumWidth(16_777_215 if inspector_only else 400)
        self.center.setVisible(not (navigation_only or inspector_only))
        if rail_changed and not navigation_only and not inspector_only:
            self.split.setSizes([76 if icons else self.desktop_sizes[0], self.desktop_sizes[1], self.desktop_sizes[2]])
        self.update_toolbar()

    def toggle_inspector(self):
        if self.compact_window():
            self.compact_pane = None if self.compact_pane == "inspector" else "inspector"
        else:
            self.inspect_visible = not self.inspect_visible
        self.update_sidebars()

    def show_inspector(self, tab):
        if self.mode:
            self.set_mode("")
        self.inspector_transition.clear()
        fade = tab != self.inspect_view and self.motion_enabled()
        self.inspect_view = tab
        if not self.inspector.isVisible():
            self.toggle_inspector()
        self.update_inspector()
        self.inspector_transition.show(fade)

    def toggle_sidebar(self):
        if self.compact_window():
            self.compact_pane = ("navigation" if self.icon_rail or not self.rail.isVisible() else "hidden")
        else:
            self.sidebar_visible = not self.sidebar_visible
        self.update_sidebars()

    def update_inspector(self):
        self.refresh_queue_rows = None
        self.empty(self.inspect_layout)
        tint = self.art.ambient(self.current.artwork) if self.current and self.inspect_view == "Playing" else self.colors()["tint"]
        self.inspector.set_tint(tint, animate=self.motion_enabled())
        self.output_label = None
        self.stream_label = None
        self.processing_label = None
        self.inspector_cover = None
        self.inspector_scroll = None
        self.lyric_list = None
        self.spectrum = None
        self.companion_inspector = self.song_is_current()
        tabs = QWidget()
        line = stack(tabs, horizontal=True, spacing=1)
        choices = []
        for name in ("Playing", "Queue", "Lyrics"):
            tab = button(self.text(name), lambda _checked=False, tab=name: self.show_inspector(tab), style="tab")
            chosen(tab, name == self.inspect_view)
            choices.append(tab)
        selectors = ActionGrid(choices, columns=3)
        selectors.grid.setSpacing(1)
        line.addWidget(selectors, 1)
        line.addWidget(self.control("Close panel", "close", self.toggle_inspector, size=28))
        self.inspect_layout.addWidget(tabs)
        self.inspect_layout.addWidget(rule())
        if self.inspect_view == "Queue":
            self.queue_panel()
        elif self.inspect_view == "Lyrics":
            self.lyrics_panel()
        else:
            self.playing_panel()

    def song_is_current(self):
        return bool(self.current and self.selection == ("Track", self.current.id))

    @staticmethod
    def inspector_art_size(scroll):
        # Reserve the scrollbar gutter even when hidden. Otherwise the cover
        # can repeatedly make the scrollbar appear and disappear near a fit.
        available = scroll.contentsRect().width() - scroll.verticalScrollBar().sizeHint().width()
        return max(1, min(330, available))

    def stream_description(self):
        if self.current.server_id == "audius":
            return self.text("Audius stream")
        request = (self.text("Requested up to {rate} kbps").format(rate=self.stream_cap)
                   if self.stream_cap else self.text("Original audio requested"))
        rate = self.engine.remote_bitrate
        actual = (self.text("Reported {rate} kbps").format(rate=round(rate / 1000))
                  if rate else self.text("Bitrate unverified"))
        return f"{request} · {actual}"

    def playing_panel(self):
        track = self.current
        scroll = QScrollArea()
        WheelScroll(scroll, self.motion_enabled)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea, QWidget#nowSurface {background:transparent}")
        content = QWidget()
        content.setObjectName("nowSurface")
        inside = stack(content, margins=(0, 2, 0, 5), spacing=10)
        self.inspect_layout.addWidget(scroll, 1)
        scroll.setWidget(content)
        if track and track.live:
            self.heading(inside, track.title, subtitle=self.text("Live Internet radio"))
            now = label(" · ".join(filter(None, self.radio_now)) or self.text("The station has not reported a track."), "muted")
            now.setWordWrap(True)
            inside.addWidget(now)
            inside.addWidget(button(self.text("Retry station"), lambda: self.open_track(track.id), style="flat"))
            inside.addWidget(button(self.text("Save station"), lambda: self.save_radio_station(track.id), style="flat"))
            bookmark = button(self.text("Bookmark reported song"), self.bookmark_radio, style="flat")
            bookmark.setEnabled(bool(self.radio_now[0]))
            inside.addWidget(bookmark)
            inside.addStretch()
            return
        if not self.companion_inspector:
            self.inspector_scroll = scroll
            scroll.installEventFilter(self)
            size = self.inspector_art_size(scroll)
            image = self.art.widget(track.artwork if track else "", (track.album or track.title) if track else "",
                                    size, ambient=True)
            self.inspector_cover = image
            inside.addWidget(image, 0, Qt.AlignmentFlag.AlignHCenter)
            caption = label(track.title if track else self.text("Nothing playing"), "section")
            caption.setWordWrap(True)
            inside.addWidget(caption)
            credit = label(track.credit if track else self.text("Choose a track to see its artwork and audio details."), "muted")
            credit.setWordWrap(True)
            inside.addWidget(credit)
        if track:
            if not self.companion_inspector:
                inside.addWidget(button(self.text("Track details"), self.open_current_details, style="flat"))
                if track.album and (not track.server_id or track.remote_album):
                    inside.addWidget(button(track.album, lambda: self.open_track_album(track), style="nav"))
                inside.addWidget(rule())
            if track.server_id:
                self.server_controls(inside, track)
            self.heading(inside, "Signal path")
            source = "   ·   ".join(part for part in (
                track.codec, f"{track.rate / 1000:g} kHz" if track.rate else "",
                f"{track.depth}-bit" if track.depth else "", f"{track.channels} ch" if track.channels else "",
            ) if part)
            if source or track.server_id or track.bitrate:
                inside.addWidget(label(self.text("Source format"), "caption"))
            if track.server_id:
                self.stream_label = label(self.stream_description(), "muted")
                self.stream_label.setWordWrap(True)
                inside.addWidget(self.stream_label)
            elif source:
                source_line = label(source, "strong")
                source_line.setWordWrap(True)
                inside.addWidget(source_line)
            if track.bitrate:
                inside.addWidget(label(f"Source bitrate  {track.bitrate // 1000} kbps", "mono"))
            inside.addWidget(label(self.text("App processing"), "caption"))
            self.processing_label = label(self.processing_summary(), "muted")
            self.processing_label.setWordWrap(True)
            inside.addWidget(self.processing_label)
            sink = label(self.text("Negotiated GStreamer sink input"), "caption")
            sink.setWordWrap(True)
            sink.setToolTip(self.text("The physical device format may differ."))
            inside.addWidget(sink)
            self.output_label = label(self.engine.signal_format() or self.text("Output format unavailable"), "mono")
            self.output_label.setWordWrap(True)
            inside.addWidget(self.output_label)
            mode = self.settings.get("visual", "spectrum")
            if self.dsp["spectrum"] and mode in ("vu", "scope"):
                from .ui import AudioTrace
                self.spectrum = AudioTrace(mode, self.colors())
                self.spectrum.setAccessibleName(self.text("VU meters" if mode == "vu" else "Oscilloscope"))
                self.spectrum.setFixedHeight(56)
                inside.addWidget(self.spectrum)
            elif self.dsp["spectrum"] and "spectrum" in self.engine.filters:
                self.spectrum = Spectrum(self.colors()["accent"], self.colors()["line"], motion_enabled=self.motion_enabled)
                self.spectrum.setAccessibleName(self.text("Spectrum analyzer"))
                self.spectrum.setFixedHeight(56)
                self.spectrum.update_levels(self.levels if self.is_playing else ())
                inside.addWidget(self.spectrum)
            inside.addWidget(button(self.text("Audio settings"), self.audio_preferences, style="flat"))
            key = self.queue.peek(automatic=False)
            upcoming = self.db.track(key) if key else None
            if upcoming:
                inside.addWidget(rule())
                self.heading(inside, "Up next", "Queue", lambda: self.show_inspector("Queue"))
                inside.addWidget(self.track_preview(upcoming))
        inside.addStretch()

    def track_preview(self, track):
        widget = QWidget()
        widget.setAccessibleName(f"{track.title} · {track.credit}")
        row = stack(widget, horizontal=True, spacing=8)
        if self.settings.get("queue_covers", True):
            row.addWidget(self.art.widget(track.artwork, track.album or track.title, self.ui_size(43), ambient=True))
        names = QWidget()
        lines = stack(names, spacing=2)
        lines.addWidget(ElidedLabel(track.title, "trackTitle"))
        credit = track.credit or self.text("Unknown artist")
        lines.addWidget(ElidedLabel(" · ".join(filter(None, (credit, track.server_name))), "trackMeta"))
        row.addWidget(names, 1)
        return widget

    def queue_panel(self):
        if self.current:
            self.inspect_layout.addWidget(label(self.text("Now playing"), "caption"))
            self.inspect_layout.addWidget(self.track_preview(self.current))
        header = QWidget()
        line = stack(header, horizontal=True, spacing=4)
        line.addWidget(label(self.text("Up next"), "section"), 1)
        more = self.control("Queue actions", "more", lambda: self.queue_actions(more), size=28)
        line.addWidget(more)
        self.inspect_layout.addWidget(header)
        count = QUEUE_PAGE_SIZE
        self.queue_page = min(self.queue_page, max(0, (len(self.queue.upcoming) - 1) // count))
        start = self.queue_page * count
        keys = self.queue.upcoming[start:start + count]
        lookup = self.db.track_map(keys)
        cover_size = min(54, self.ui_size(36)) if self.settings.get("queue_covers", True) else 0
        listing = QueueList(self.art, cover_size, text_scale=self.settings.get("scale", 100))
        WheelScroll(listing, self.motion_enabled)
        listing.setAccessibleName(self.text("Up next"))
        listing.setAccessibleDescription(self.text("Drag tracks here. Alt+Up and Alt+Down move the selection. Delete removes it."))
        listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        listing.setTextElideMode(Qt.TextElideMode.ElideRight)

        def describe(item, key):
            track = lookup.get(key)
            name = track.title if track else self.text("Unavailable track")
            credit = (track.credit or self.text("Unknown artist")) if track else ""
            if track and track.live:
                credit = self.text("Live · plays until stopped")
            if track and track.server_name:
                credit = f"{credit} · {track.server_name}"
            if track and track.missing:
                status = self.text("File missing" if track.missing == 1 else "Location unavailable")
                credit = f"{credit} · {status}"
            title = " · ".join(filter(None, (name, credit)))
            item.setText(title)
            item.setToolTip(f"{title}\n{track.path}" if track and not track.streamed else title)
            item.setData(QUEUE_DISPLAY, (track.artwork if track else "", name, credit))

        for index, key in enumerate(keys, start):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, index)
            describe(item, key)
            listing.addItem(item)
        listing.itemActivated.connect(lambda item: self.jump_queue(item.data(Qt.ItemDataRole.UserRole)))
        listing.rows_dropped.connect(lambda before: self.reorder_queue(self.queue_selection, start + before))
        listing.tracks_dropped.connect(lambda ids, before: self.insert_in_queue(ids, start + before))
        listing.move_selected.connect(lambda delta: self.move_queue(self.queue_selection, delta))
        listing.remove_selected.connect(lambda: self.remove_queue(self.queue_selection))
        listing.undo.connect(self.undo_queue)
        listing.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        def context_menu(point):
            item = listing.itemAt(point)
            if item and (track := lookup.get(keys[listing.row(item)])) and track.missing:
                menu = PlayerMenu(self)
                self.recovery_actions(menu, track)
                menu.exec(listing.viewport().mapToGlobal(point))

        listing.customContextMenuRequested.connect(context_menu)
        if not keys:
            hint = label(self.text("Drag tracks here or add them from a track menu."), "muted")
            hint.setWordWrap(True)
            self.inspect_layout.addWidget(hint)
        self.inspect_layout.addWidget(listing, 1)
        recovery = QWidget()
        recovery_layout = stack(recovery, spacing=3)
        self.inspect_layout.addWidget(recovery)
        selected = [row - start for row in self.queue_selection if start <= row < start + len(keys)]
        if selected:
            listing.setCurrentRow(selected[0])
            for row in selected:
                listing.item(row).setSelected(True)
        if self.queue_focus:
            listing.setFocus()
            self.queue_focus = False

        def update_recovery():
            track = lookup.get(keys[listing.row(listing.currentItem())]) if listing.currentItem() else None
            self.empty(recovery_layout)
            if track and track.missing:
                self.recovery_controls(recovery_layout, track)
            recovery.setVisible(bool(track and track.missing))

        def selected_rows_changed():
            self.queue_selection = [start + row for row in listing.selection_rows()]

        def refresh_rows():
            if start != self.queue_page * count:
                return False
            page = self.queue.upcoming[start:start + count]
            if len(page) != len(keys) or not set(page).issubset(keys):
                return False
            # Keep position roles, row geometry and the viewport. Signal-block selection
            # while restoring it so a selection spanning two pages stays intact.
            with QSignalBlocker(listing):
                for row, key in enumerate(page):
                    if keys[row] != key:
                        describe(listing.item(row), key)
                keys[:] = page
                listing.clearSelection()
                visible = [i - start for i in self.queue_selection if start <= i < start + len(page)]
                if visible:
                    listing.setCurrentRow(visible[0])
                    for row in visible:
                        listing.item(row).setSelected(True)
                    listing.scrollToItem(listing.item(visible[0]))
            update_recovery()
            listing.setFocus()
            self.queue_focus = False
            return True

        self.refresh_queue_rows = refresh_rows
        listing.itemSelectionChanged.connect(selected_rows_changed)
        listing.currentItemChanged.connect(lambda *_: update_recovery())
        update_recovery()
        if keys:
            tools = QWidget()
            line = stack(tools, horizontal=True, spacing=4)
            line.addWidget(self.control("Move selection up", "up", lambda: listing.move_selected.emit(-1), size=28))
            line.addWidget(self.control("Move selection down", "down", lambda: listing.move_selected.emit(1), size=28))
            line.addWidget(self.control("Remove selection", "close", listing.remove_selected.emit, size=28))
            if start or start + count < len(self.queue.upcoming):
                before = self.control("Previous queue page", "back", lambda: self.move_queue_page(-1), size=28)
                after = self.control("Next queue page", "forward", lambda: self.move_queue_page(1), size=28)
                before.setEnabled(start > 0)
                after.setEnabled(start + count < len(self.queue.upcoming))
                line.addWidget(before)
                line.addWidget(label(f"{self.queue_page + 1}", "mono"))
                line.addWidget(after)
            line.addStretch()
            self.inspect_layout.addWidget(tools)

    def queue_actions(self, anchor):
        menu = PlayerMenu(self)
        menu.addAction(self.text("Undo queue edit"), self.undo_queue).setEnabled(self.can_undo_queue())
        menu.addAction(self.text("Clear queue"), self.clear_queue).setEnabled(bool(self.queue.upcoming))
        menu.addAction(self.text("Save queue as playlist…"), self.save_queue_as_playlist).setEnabled(
            bool(self.current or self.queue.upcoming))
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def move_queue_page(self, offset):
        self.queue_page += offset
        self.queue_focus = True
        self.update_inspector()

    def lyrics_panel(self):
        self.inspect_layout.addWidget(label(self.text("Lyrics"), "section"))
        if self.current and not self.current.live:
            from .lookup import lookup_lyrics
            from .online import online_client
            track = self.current
            actions = [button(self.text("Attach lyrics file…"), lambda: self.attach_lyrics(track), style="flat"),
                       button(self.text("Find lyrics…"),
                              lambda: lookup_lyrics(self, online_client(self), track, alternate=True), style="flat")]
            if self.lyrics:
                source, _, shift = selected_lyrics(self.db, track)
                actions.append(button(f"{self.text(source)} · {shift:+} ms",
                                      lambda: self.lyric_options(track), style="flat"))
            self.inspect_layout.addWidget(ActionGrid(actions, columns=2))
        if not self.lyrics:
            hint = label(self.text("Lyrics appear here when a track has embedded lyrics, or a matching .lrc or .txt file."), "muted")
            hint.setWordWrap(True)
            self.inspect_layout.addWidget(hint)
            self.inspect_layout.addStretch()
            return
        self.lyric_list = LyricsView(self.lyrics, self.motion_enabled)
        self.lyric_list.setAccessibleName(self.text("Lyrics"))
        self.lyric_list.itemActivated.connect(
            lambda item: self.seek(item.data(Qt.ItemDataRole.UserRole)) if item.data(Qt.ItemDataRole.UserRole) is not None else None)
        self.inspect_layout.addWidget(self.lyric_list, 1)

    def play_track(self, key, *, offset=0):
        self.queue.start_track(key)
        self.open_track(key, offset=offset)

    def play_collection(self, ids, offset=0, *, skip_unavailable_head=False):
        if not 0 <= offset < len(ids):
            return
        offset = sum(key > 0 for key in ids[:offset])
        ids = [key for key in ids if key > 0]
        if not ids:
            self.notify("Choose a station to play it live.")
            return
        if ids and 0 <= offset < len(ids):
            self.queue_undo = None
            self.queue_selection = ()
            self.queue.start(ids, offset)
            first = self.db.track(ids[offset]) if skip_unavailable_head else None
            if skip_unavailable_head and (not first or first.missing):
                self.queue.insert(0, [ids[offset]])
                self.queue.current = self.current.id if self.current else None
                if not self.advance_queue(automatic=False):
                    self.queue_edited()
                    self.notify(self.text("No available tracks in the queue."))
            else:
                self.open_track(ids[offset])

    def open_track(self, key, *, playing=True, offset=0, after_eos=False, local_source=None):
        if self.listenbrainz:
            self.listenbrainz.reset_track()
        self.queue_dirty = True
        track = self.db.track(local_source if local_source is not None else key)
        self.radio_retry_at = self.radio_start_by = None
        self.radio_pending = None
        self.radio_urls = []
        self.radio_now = ("", "")
        self.server_pending = self.server_connect_by = None
        self.failed_server_key = None
        self.stream_cap = 0
        if sources.kind(track) in ("server", "audius", "jamendo"):
            self.engine.stop()
            self.queue.current = key
            self.prepared_key = None
            self.current = track
            self.position = offset
            self.is_playing = playing
            self.counted = bool(offset)
            self.lyrics = self.track_lyrics(track)
            self.levels = ()
            self.notify("")
            if playing:
                self.start_server_track(track, offset)
            self.update_transport()
            self.update_inspector()
            self.refresh_mode()
            self.save_state()
            return
        if sources.kind(track) == "radio":
            self.engine.stop()
            self.queue.current = key
            self.prepared_key = None
            self.current = track
            self.position = 0
            self.is_playing = playing
            self.counted = True
            self.lyrics = self.levels = ()
            self.radio_timer = sources.RadioTimer(self.settings.get("radio_minutes", 0))
            self.radio_retries = self.radio_index = 0
            self.radio_rechecked = self.radio_probe = False
            self.radio_metadata = True
            self.radio_tried.clear()
            self.radio_discovery_id, alternate = self.db.station_links(key)
            self.radio_urls = sources.station_addresses(track, alternate)
            self.notify("")
            if playing:
                self.start_radio()
            self.update_transport()
            self.update_inspector()
            self.refresh_mode()
            self.save_state()
            return
        if not sources.available(track):
            if local_source is not None:
                self.failed_server_key = key
                self.notify("No matching local copy is available.")
                return
            if track and not track.missing:
                self.db.write("UPDATE tracks SET missing=? WHERE id=? AND missing=0", (OFFLINE, track.id))
            self.engine.stop()
            self.current = None
            self.position = 0
            self.is_playing = False
            self.notify("The selected track is unavailable. Check its music location.")
            self.update_transport()
            self.update_inspector()
            return
        previous = self.current
        self.queue.current = key
        self.current = track
        self.position = offset
        self.is_playing = playing
        self.counted = bool(offset)
        self.levels = ()
        self.notify("")
        upcoming = sources.preload(track, self.next_available_track())
        self.prepared_key = upcoming.id if upcoming else None
        gain = self.track_gain(track)
        continued = (after_eos and previous and track.cue_path and previous.cue_path == track.cue_path
                     and previous.path == track.path and self.track_gain(previous) == gain
                     and self.engine.continue_segment(track.segment_start, track.segment_end))
        if not continued and not self.engine.load(track.path, playing=playing, offset=offset,
                                following=upcoming.path if upcoming else None,
                                gain=gain, following_gain=self.track_gain(upcoming),
                                segment=(track.segment_start, track.segment_end)):
            self.is_playing = False
            self.notify("Playback could not start. Check the audio device and installed decoders.")
        self.lyrics = self.track_lyrics(track)
        self.update_transport()
        self.update_inspector()
        self.refresh_mode()
        self.save_state()

    def reopen_current(self, **options):
        key = self.queue.current or self.current.id
        self.open_track(key, local_source=self.current.id if key != self.current.id else None, **options)

    def next_available_track(self, *, automatic=True):
        first = self.queue.peek(automatic=automatic)
        if first is None:
            return None
        track = self.db.track(first)
        if track and not track.missing:
            return track
        if automatic and self.queue.repeat == 2:
            return None
        keys = self.queue.candidates()
        for start in range(1, len(keys), QUEUE_PAGE_SIZE):
            batch = keys[start:start + QUEUE_PAGE_SIZE]
            tracks = self.db.track_map(batch)
            for key in batch:
                if (candidate := tracks.get(key)) and not candidate.missing:
                    return candidate
        return None

    def prepare_following(self):
        upcoming = sources.preload(self.current, self.next_available_track())
        if self.engine.set_following(upcoming.path if upcoming else None, gain=self.track_gain(upcoming)):
            self.prepared_key = upcoming.id if upcoming else None

    def track_gain(self, track):
        if track and not track.streamed and self.dsp.get("replaygain") and not self.dsp.get("bypass"):
            return fallback_gain(self.db.replaygain(track.id), self.dsp.get("album_gain", False), self.dsp.get("preamp", 0))
        return 0.0

    def check_updates_background(self):
        if connectivity.offline.is_set() or not self.settings.get("auto_update", False) or self.closing or self.update_pending is not None:
            return
        now = time.time()
        if now - self.update_last_check < 86_400:
            return
        self.update_last_check = now
        self.db.configure("update_last_check", now)
        from threading import Event

        from .updates import published_releases

        result = SimpleQueue()
        self.update_pending = result

        def check():
            try:
                result.put(published_releases(Event()))
            except (ValueError, OSError):
                result.put(None)

        Thread(target=check, name="Stoctave release check", daemon=True).start()

    def poll_updates(self):
        if self.update_pending is None:
            return
        try:
            releases = self.update_pending.get_nowait()
        except Empty:
            return
        self.update_pending = None
        if releases:
            from .updates import installed_version, version_key

            self.release_history = releases
            if self.settings_view:
                self.settings_view.show_releases(releases)
            if version_key(releases[0].version) > version_key(installed_version()):
                self.notify(self.text("Stoctave {version} is available in Settings → About.").format(
                    version=releases[0].version))

    def poll_end(self):
        if self.audio_timer.isActive() and not self.closing:
            self.poll_audio()

    def poll_audio(self):
        self.poll_updates()
        live = self.current and self.current.live
        now = time.monotonic()
        self.poll_server(now)
        if live and self.is_playing:
            self.poll_radio()
            if self.radio_retry_at is not None and now >= self.radio_retry_at:
                self.start_radio()
            elif self.radio_start_by is not None and now >= self.radio_start_by:
                self.radio_failed("The station did not start sending audio in time.")
        dock = self.settings.get("transport_spectrum", True) and self.transport_spectrum.isVisible()
        visible = bool(self.spectrum and self.spectrum.isVisible() and self.is_playing and not self.isMinimized())
        mode = getattr(self.spectrum, "mode", "spectrum")
        analyzer = dock or (visible and mode == "spectrum")
        if visible and mode == "scope":
            self.spectrum.update_levels(self.engine.scope_samples())
        measuring = bool(self.is_playing and self.isVisible() and not self.isMinimized() and analyzer)
        self.engine.spectrum_messages(measuring)
        popup = self.equalizer_popup
        meter = bool(popup and popup.isVisible() and self.is_playing and not self.isMinimized())
        collect = bool(self.waveforms.stream_bins and self.is_playing)
        self.engine.meter_messages(meter or collect or (visible and mode == "vu"))
        for event, message in self.engine.poll():
            if event == "device-removed" and self.engine.device and message == self.engine.device:
                self.recover_output()
                break
            elif event == "output-error":
                self.recover_output(message)
                break
            elif event == "device-added" and not self.engine.device and message == self.settings.get("device"):
                self.notify("Your preferred output is available again. Select it in the audio output menu.")
            elif live and event in ("ended", "error", "radio-error"):
                if event == "radio-error":
                    self.radio_failed(*message)
                else:
                    self.radio_failed("The station stopped sending audio.")
                break
            elif live and event == "radio-ready":
                self.radio_start_by = None
                recent = self.db.setting("recent_stations", [])
                if not recent or recent[0] != self.current.id:
                    self.db.configure("recent_stations", [self.current.id] + [k for k in recent if k != self.current.id][:5])
                self.notify("")
            elif live and event == "radio-tags":
                title, artist = (" ".join(value.split())[:250] for value in message)
                changed = title or self.radio_now[0], artist or (self.radio_now[1] if not title else "")
                if changed != self.radio_now:
                    self.radio_now = changed
                    self.update_transport()
                    if self.inspect_view == "Playing":
                        self.update_inspector()
            elif event == "server-seekable":
                self.seekbar.setEnabled(self.can_seek())
            elif event == "server-bitrate" and self.current and self.stream_label:
                self.stream_label.setText(self.stream_description())
            elif event == "server-ready" and self.current and self.current.server_id:
                self.server_connect_by = None
                self.notify("")
                self.update_transport()
            elif event == "ended":
                if not self.advance_queue(automatic=True):
                    self.is_playing = False
                    self.engine.stop()
                    self.position = 0
                    self.update_transport()
                    self.save_state()
            elif event == "advance" and getattr(self, "prepared_key", None):
                key = self.prepared_key
                track = self.db.track(key)
                if track and Path(track.path).absolute().as_uri() == message:
                    self.queue_selection = ()
                    if self.queue.peek() == key:
                        self.queue.advance()
                    else:
                        keys = self.queue.candidates()
                        if key in keys:
                            self.queue.take(keys.index(key))
                        else:
                            self.queue.start_track(key)
                    self.queue_dirty = True
                    self.current = track
                    self.counted = False
                    if self.listenbrainz:
                        self.listenbrainz.reset_track()
                    self.lyrics = self.track_lyrics(track)
                    self.prepare_following()
                    self.update_transport()
                    self.update_inspector()
                    self.refresh_mode()
                    self.save_state()
            elif event == "rms" and visible and mode == "vu":
                self.spectrum.update_levels(message)
            elif event == "stream-peak" and collect:
                self.waveforms.record_peak(*message)
            elif event == "peak" and meter:
                popup.show_peak(max(message, default=-120))
            elif event == "spectrum":
                if measuring:
                    self.update_spectrum(message if self.is_playing else ())
            elif event == "error":
                if self.current and self.current.server_id:
                    self.server_failed(message)
                    break
                self.server_connect_by = None
                self.is_playing = False
                self.engine.stop()
                self.notify(message)
                self.update_transport()
                self.save_state()
                break
        if live and self.current and self.current.live:
            ready = (self.is_playing and self.radio_retry_at is None and self.radio_start_by is None
                     and not self.engine.buffering and self.engine.wanted == playback.Gst.State.PLAYING)
            if self.radio_timer.expired(now, ready):
                if not self.advance_queue(automatic=False):
                    self.toggle_play()
                self.notify("Radio timer finished.")
        if self.current and not self.current.live:
            current_position = self.engine.position()
            if self.engine.wanted != playback.Gst.State.NULL and (
                    not self.current.server_id or self.engine.remote_ready):
                self.position = current_position
            if (self.is_playing and not self.counted and (not self.current.server_id or self.engine.remote_ready)
                    and self.position >= min(1000, self.current.duration // 2 or 1000)):
                event = self.db.mark_played(self.current.id, self.listenbrainz.listen.playback_id
                                            if self.listenbrainz else "")
                if self.listenbrainz:
                    self.listenbrainz.history_event = event
                self.counted = True
            self.refresh_clock()
            now = time.monotonic()
            if self.listenbrainz and self.listenbrainz.routes:
                self.listenbrainz.observe(self.current, self.position, now,
                    self.is_playing and not self.engine.buffering and self.engine.pending_seek is None
                    and (not self.current.server_id or self.engine.remote_ready))
            if self.output_label and self.output_label.isVisible() and now - self.signal_polled_at >= .5:
                self.signal_polled_at = now
                value = self.engine.signal_format() or "Negotiated sink input unavailable"
                if self.output_label.text() != value:
                    self.output_label.setText(value)
            if self.lyrics and self.lyrics[0][0] is not None:
                import bisect
                row = bisect.bisect_right(self.lyrics, self.position, key=lambda line: line[0]) - 1
                detail = self.page_lyrics if self.selection == ("Track", self.current.id) else None
                immersive = getattr(self, "immersive", None)
                full = immersive[1] if immersive and immersive[0] == self.current.id else None
                for listing in (self.lyric_list, detail, full):
                    if listing:
                        listing.set_active(row)
        self.sync_windows_media()
        if self.mpris:
            self.mpris.sync()

    def sync_windows_media(self, *, force=False):
        if sys.platform != "win32" or self.closing:
            return
        track = self.current
        if self.windows_media is None:
            if not track:
                return
            from .windows_media import WindowsMedia
            self.windows_media = WindowsMedia(int(self.winId()))
        ready = self.windows_media.ready
        for shortcut in self.media_actions:
            if shortcut.isEnabled() == bool(ready):
                shortcut.setEnabled(not ready)
        if ready is False:
            return
        duration = track.duration if track and self.can_seek() else 0
        position = max(0, min(duration, self.position))
        status = 2 if track and self.is_playing else 1 if track else 0
        can_next = self.queue.peek(automatic=False) is not None
        snapshot = (track, status, can_next, duration, position // 1000)
        if force or snapshot != self.media_snapshot:
            self.media_snapshot = snapshot
            metadata = (track.title, track.artist, track.album,
                        str(self.db.artwork / track.artwork) if track.artwork else "") if track else ("", "", "", "")
            self.windows_media.update(metadata, (status, can_next, duration, position))

    def nativeEvent(self, event_type, message):
        media = getattr(self, "windows_media", None)
        taskbar = getattr(self, "windows_taskbar", None)
        if (taskbar or media and media.ready) and bytes(event_type) == b"windows_generic_MSG":
            from ctypes.wintypes import MSG
            from .windows_media import MEDIA_MESSAGE
            event = MSG.from_address(int(message))
            if media and media.ready and event.message == MEDIA_MESSAGE:
                self.media_command(event.wParam, event.lParam)
                return True, 0
            if taskbar and not self.closing:
                if taskbar.created_message and event.message == taskbar.created_message:
                    QTimer.singleShot(0, self.attach_windows_taskbar)
                from .windows_taskbar import THUMB_CLICKED, THUMB_NEXT, THUMB_PREVIOUS, THUMB_TOGGLE, WM_COMMAND
                if event.message == WM_COMMAND and event.wParam >> 16 == THUMB_CLICKED and not event.lParam:
                    actions = {THUMB_PREVIOUS: self.previous, THUMB_TOGGLE: self.toggle_play, THUMB_NEXT: self.next}
                    if action := actions.get(event.wParam & 0xffff):
                        action()
                        return True, 0
        return super().nativeEvent(event_type, message)

    def attach_windows_taskbar(self):
        if self.windows_taskbar and not self.closing:
            self.windows_taskbar.attach(int(self.winId()))
            self.sync_windows_taskbar()

    def sync_windows_taskbar(self):
        if self.windows_taskbar and self.windows_taskbar.handle:
            self.windows_taskbar.update(
                (self.is_playing, self.previous_button.isEnabled(), self.play_button.isEnabled(), self.next_button.isEnabled()),
                (self.text("Previous track"), self.text("Pause" if self.is_playing else "Play"), self.text("Next track")),
            )

    def media_command(self, command, position):
        if self.closing:
            return
        if (command == 1 and not self.is_playing) or (command == 2 and self.is_playing):
            self.toggle_play()
        elif command == 3:
            self.next()
        elif command == 4:
            self.previous()
        elif command == 5:
            self.server_pending = self.server_connect_by = None
            self.engine.stop()
            self.is_playing = False
            self.position = 0
            self.update_transport()
            self.refresh_mode()
            self.save_state()
        elif command == 6:
            self.seek(position)
            self.sync_windows_media(force=True)

    def refresh_clock(self):
        if self.seekbar.isSliderDown():
            return
        position = self.position if self.current else 0
        with QSignalBlocker(self.seekbar):
            self.seekbar.setValue(position)
        self.show_position(position)

    def show_position(self, position):
        if self.current and self.current.live:
            self.elapsed.setText(self.text("Live"))
            self.remaining.clear()
            return
        self.elapsed.setText(clock(position))
        length = self.current.duration if self.current else 0
        self.remaining.setText("−" + clock(length - position))

    def update_waveform(self, peaks):
        self.seekbar.set_peaks(peaks)

    def can_seek(self):
        return bool(self.current and self.current.duration
                    and (not self.current.server_id or self.engine.remote_seekable))

    def seek(self, position):
        if self.can_seek() and not self.closing:
            if self.listenbrainz:
                self.listenbrainz.silence()
            position = max(0, min(position, self.current.duration))
            previous_position = self.position
            if self.engine.wanted == playback.Gst.State.NULL:
                self.reopen_current(playing=False, offset=position)
            elif self.engine.seek(position):
                self.position = position
            self.refresh_clock()
            if self.mpris and self.position != previous_position:
                self.mpris.seeked(self.position)

    def toggle_play(self):
        if not self.current:
            if self.queue.upcoming:
                self.next()
                return
            tracks = self.db.tracks(sort="added", limit=1)
            if tracks:
                self.play_track(tracks[0].id)
            return
        if self.current.live:
            if self.is_playing:
                self.is_playing = False
                self.radio_retry_at = self.radio_start_by = None
                self.radio_pending = None
                self.engine.stop()
                self.notify("")
                self.update_transport()
            else:
                timer = self.radio_timer
                self.open_track(self.current.id)
                if timer.remaining:
                    timer.last = None
                    self.radio_timer = timer
            return
        if self.server_pending is not None:
            self.server_pending = None
            self.is_playing = False
            self.notify("")
            self.update_transport()
            return
        if self.engine.wanted == playback.Gst.State.NULL:
            self.reopen_current(offset=self.position)
            return
        if self.listenbrainz:
            self.listenbrainz.silence()
        self.is_playing = not self.is_playing
        self.engine.set_playing(self.is_playing)
        if not self.is_playing:
            self.update_spectrum(())
        self.update_play_state()
        self.sync_windows_media(force=True)
        if self.mpris:
            self.mpris.sync()
        if self.windows_taskbar and self.windows_taskbar.handle:
            QTimer.singleShot(0, self.sync_windows_taskbar)

    def previous(self):
        if self.current and self.can_seek() and self.position > 3000:
            self.seek(0)
        elif self.current:
            self.queue_dirty = True
            had_previous = bool(self.queue.previous)
            key = self.queue.back()
            if not had_previous:
                self.seek(0)
            else:
                self.open_track(key)

    def next(self):
        if not self.advance_queue(automatic=False):
            self.notify(self.text("No available tracks in the queue."))

    def advance_queue(self, *, automatic):
        track = self.next_available_track(automatic=automatic)
        if not track:
            return False
        if self.queue.peek(automatic=automatic) == track.id:
            self.queue.advance(automatic=automatic)
            self.queue_selection = ()
            self.open_track(track.id, after_eos=automatic)
        else:
            self.queue.take(self.queue.candidates().index(track.id))
            self.queue_selection = ()
            self.open_track(track.id, after_eos=automatic)
        return True

    def toggle_shuffle(self):
        self.queue.shuffle(not self.queue.shuffled)
        self.queue_edited()

    def toggle_repeat(self):
        self.queue.repeat = (self.queue.repeat + 1) % 3
        self.queue_edited()

    def enqueue(self, ids, next_up=False):
        ids = [key for key in ids if key > 0]
        if not ids:
            return
        self.queue.insert(0 if next_up else len(self.queue.upcoming), ids, priority=next_up)
        self.queue_edited()

    def queue_edited(self, selection=(), *, focus=False, can_undo=False):
        if not can_undo:
            self.queue_undo = None
        self.queue_selection = selection
        self.queue_focus = focus
        if focus and selection:
            self.queue_page = selection[0] // QUEUE_PAGE_SIZE
        self.queue_dirty = True
        self.prepare_following()
        self.update_transport()
        self.update_inspector()
        self.save_state()

    def move_queue(self, rows, delta):
        self.edit_queue_order(rows, self.queue.move, delta)

    def reorder_queue(self, rows, before):
        self.edit_queue_order(rows, self.queue.reorder, before)

    def edit_queue_order(self, rows, operation, target):
        edit = QueueEdit(self.queue, rows)
        if selection := operation(edit.selection, target):
            if undo := edit.finish(self.queue):
                self.queue_undo = undo
                self.queue_selection = selection
                self.queue_page = selection[0] // QUEUE_PAGE_SIZE
                self.queue_focus = True
                self.queue_dirty = True
                # A missing first entry can make a later row the real preload target.
                if self.current and (edit.before[0][0] != self.queue.upcoming[0]
                                     or getattr(self, "prepared_key", None) != self.queue.upcoming[0]):
                    self.prepare_following()
                if self.refresh_queue_rows and not self.refresh_queue_rows():
                    self.update_inspector()
                # Bound the delay even if a key is held down. closeEvent also saves.
                if not self.queue_save_timer.isActive():
                    self.queue_save_timer.start(200)

    def insert_in_queue(self, ids, before):
        ids = [key for key in ids if key > 0]
        if ids:
            self.queue.insert(before, ids)
            self.queue_edited(list(range(before, before + len(ids))), focus=True)

    def remove_queue(self, rows):
        upcoming = self.queue.upcoming
        removed = {row for row in rows if 0 <= row < len(upcoming)}
        if removed:
            edit = QueueEdit(self.queue, removed)
            self.queue.remove(removed)
            remaining = self.queue.upcoming
            self.queue_undo = edit.finish(self.queue)
            self.queue_edited([min(min(removed), len(remaining) - 1)] if remaining else [], focus=True, can_undo=True)

    def clear_queue(self):
        self.remove_queue(range(len(self.queue.upcoming)))

    def can_undo_queue(self):
        return bool(self.queue_undo and self.queue_undo.applies(self.queue))

    def undo_queue(self):
        if self.can_undo_queue():
            edit, self.queue_undo = self.queue_undo, None
            self.queue.restore(edit.before)
            self.queue_edited(edit.selection, focus=True)

    def save_queue_as_playlist(self):
        ids = ([self.current.id] if self.current else []) + self.queue.upcoming
        if ids:
            self.create_playlist(ids=ids)

    def jump_queue(self, index, *, after_eos=False):
        if 0 <= index < len(self.queue.upcoming):
            track = self.db.track(self.queue.upcoming[index])
            if not track or track.missing:
                self.notify(self.text("The selected track is unavailable. Check its music location."))
                return
            key = self.queue.take(index)
            self.queue_selection = ()
            self.open_track(key, after_eos=after_eos)

    def toggle_favorite(self, key):
        if key < 0:
            self.db.write("UPDATE radio_stations SET favorite=1-favorite,saved=1 WHERE id=?", (-key,))
        else:
            self.db.write("UPDATE tracks SET favorite=1-favorite WHERE id=?", (key,))
        if self.current and self.current.id == key:
            self.current = self.db.track(key)
            self.update_transport()
        self.capture_page()
        self.render()

    def toggle_mute(self):
        if self.volume == 0:
            self.volume_bar.setValue(self.settings.get("last_volume", 74))
            return
        self.muted = not self.muted
        self.apply_volume()

    def change_volume(self, value):
        self.volume = value
        if value > 0:
            self.muted = False
            self.settings["last_volume"] = value
        self.apply_volume()

    def apply_volume(self):
        self.engine.volume(self.volume / 100, self.muted)
        self.settings.update(volume=self.volume, muted=self.muted)
        self.update_volume_display()
        if self.mpris:
            self.mpris.sync()
        if self.processing_label:
            self.processing_label.setText(self.processing_summary())

    def update_volume_display(self):
        silent = self.muted or self.volume == 0
        self.volume_bar.set_muted(silent)
        action = self.text("Unmute" if silent else "Mute")
        self.volume_button.setIcon(icon("mute" if silent else "volume", self.colors()["dim"]))
        self.volume_button.setAccessibleName(action)
        self.volume_button.setToolTip(action)
        level = f"{self.volume}%"
        self.volume_bar.setToolTip(f"{self.text('Muted')} · {level}" if self.muted else level)
        self.volume_readout.setMinimumWidth(self.volume_readout.fontMetrics().horizontalAdvance("100%") + 2)
        self.volume_readout.setText(level)

    def processing_summary(self):
        filters = {"reserve": "Automatic headroom", "rgvolume": "ReplayGain", "equalizer-10bands": "EQ",
                   "rglimiter": "Soft limiter", "volume": "Preamp", "audiopanorama": "Balance"}
        processing = [self.text(filters[key]) for key in self.engine.filters if key in filters
                      and (key != "equalizer-10bands" or any(self.dsp["bands"]))]
        if self.dsp.get("bypass"):
            processing = [self.text("DSP bypass")]
        if self.volume < 100 or self.muted:
            processing.append(self.text("Muted" if self.muted or not self.volume else "App volume"))
        return " · ".join(processing) if processing else self.text("GStreamer → system audio")

    def update_spectrum(self, levels):
        self.levels = levels
        self.transport_spectrum.update_levels(levels if self.settings.get("transport_spectrum", True) else ())
        if getattr(self, "spectrum", None) and (not levels or isinstance(self.spectrum, Spectrum)):
            self.spectrum.update_levels(levels)

    def output_dsp(self, dsp, transport_spectrum, visual=None):
        show = dsp["spectrum"] and (visual or self.settings.get("visual", "spectrum")) == "spectrum"
        output = dsp.copy()
        if output.pop("bypass", False):
            output.update(replaygain=False, preamp=0, balance=0, bands=[0]*10, auto_headroom=False, limiter=False)
        return output | {"meter": True, "spectrum": self.engine.supports("spectrum") and (show or transport_spectrum)}

    def output_menu(self):
        menu = PlayerMenu(self)
        system = menu.addAction(self.text("System default"), lambda: self.change_device(""))
        system.setCheckable(True)
        system.setChecked(not self.engine.device)
        for key, (name, _device) in self.engine.devices().items():
            item = menu.addAction(name, lambda key=key: self.change_device(key))
            item.setCheckable(True)
            item.setChecked(key == self.engine.device)
        menu.exec(self.cursor().pos())

    def change_device(self, key):
        offset = self.position
        if not self.engine.choose_device(key):
            self.notify("The selected audio output is unavailable.")
            return
        self.settings["device"] = key
        if self.current:
            self.reopen_current(playing=self.is_playing, offset=offset)
        self.save_state()

    def recover_output(self, reason=None):
        """Keep the preferred device saved while temporarily using system output."""
        track, position, playing = self.current, self.position, self.is_playing
        self.engine.choose_device("")
        if track:
            self.reopen_current(playing=playing, offset=position)
        self.update_inspector()
        self.notify("Audio output failed. Using the system default." if reason
                    else "Audio output disconnected. Using the system default.")
        if reason:
            self.notice_label.setToolTip(reason)

    def set_mode(self, mode):
        old = self.mode
        if old == "Mini player" and mode != old:
            self.settings["mini_width"] = self.width()
        if mode == "Mini player" and old != mode:
            self.mini_was_maximized = self.isMaximized()
        self.mode = mode
        if mode == "Full screen" and old != mode:
            self.fullscreen_was_maximized = self.isMaximized()
        if mode and not old:
            self.regular_size = self.size()
        mode_container = getattr(self, "mode_container", None)
        if mode_container and mode_container.parent() is self.player_view:
            mode_container.hide()
            mode_container.deleteLater()
            self.player_view.layout().removeWidget(mode_container)
        self.mode_container = None
        self.mode_track = None
        self.split.setVisible(not mode)
        if not mode:
            self.canvas.set_backdrop(None)
        if mode:
            self.mode_container = QWidget()
            self.mode_container.setObjectName("content")
            layout = stack(self.mode_container, margins=14, spacing=8)
            header = QWidget()
            row = stack(header, horizontal=True)
            row.addWidget(ElidedLabel(self.text("Now playing"), "section"), 1)
            row.addWidget(button(self.text("Return to library"), lambda: self.set_mode(""), style="flat"))
            layout.addWidget(header)
            if mode != "Mini player":
                self.mode_track = FocusStage()
                layout.addWidget(self.mode_track, 1)
            self.player_view.layout().insertWidget(0, self.mode_container, 1)
            self.refresh_mode()
        if mode == "Full screen":
            self.showFullScreen()
        elif old == "Full screen":
            if self.fullscreen_was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
        if mode == "Mini player" or old == "Mini player":
            self.apply_window_flags()
        if mode == "Mini player":
            if self.isMaximized():
                self.showNormal()
            self.setMinimumSize(455, 195)
            width = self.settings.get("mini_width", 620)
            self.resize(min(width, self.screen().availableGeometry().width()), max(195, self.ui_size(165)))
            self.keep_on_screen()
        elif old == "Mini player":
            self.setMinimumSize(455, 380)
            self.resize(getattr(self, "regular_size", self.size()))
            if not mode and getattr(self, "mini_was_maximized", False):
                self.showMaximized()
            else:
                self.keep_on_screen()

    def keep_on_screen(self, *_):
        if self.closing or not self.isVisible() or self.isMaximized() or self.isFullScreen():
            return
        bounds = self.screen().availableGeometry()
        self.resize(self.size().boundedTo(bounds.size()))
        frame = self.frameGeometry()
        self.move(max(bounds.left(), min(frame.left(), bounds.right() - frame.width() + 1)),
                  max(bounds.top(), min(frame.top(), bounds.bottom() - frame.height() + 1)))

    def refresh_mode(self):
        if not getattr(self, "mode_container", None):
            return
        track = self.current
        artwork = track.artwork if track and self.mode_track else ""
        self.canvas.set_backdrop(self.art.directory / artwork if artwork else None)
        if self.mode_track:
            title = track.title if track else self.text("Nothing playing")
            self.mode_track.display(self.art, artwork, title, track.credit if track else "")

    def toggle_fullscreen(self):
        self.set_mode("" if self.mode == "Full screen" else "Full screen")

    def toggle_focus(self):
        self.set_mode("" if self.mode == "Focus" else "Focus")

    def import_menu(self):
        menu = PlayerMenu(self)
        menu.addAction(self.text("Play file…"), self.pick_play_file)
        menu.addAction(self.text("Add audio files…"), self.pick_files)
        menu.addAction(self.text("Add a music folder…"), self.pick_folder)
        menu.addAction(self.text("Import playlist…"), self.import_playlist)
        from .extensions import manage
        tools = menu.addMenu(self.text("Tools"))
        tools.addAction(self.text("Manage extensions…"), lambda: manage(self))
        tools.addAction(self.text("Convert audio…"), lambda: self.convert_audio([]))
        if self.current and not self.current.streamed:
            current = self.current
            tools.addAction(self.text("Edit file tags…"), lambda: self.edit_tags([current]))
        menu.addSeparator()
        menu.addAction(self.text("Rescan music folders"), self.rescan)
        if self.scan_thread or self.maintenance:
            menu.addAction(self.text("Cancel library work"), self.cancel_library_work)
        elif getattr(self, "pending_gain", None):
            menu.addAction(self.text("Resume ReplayGain analysis"), self.resume_gain)
        if self.tag_undo:
            menu.addAction(self.text("Review undo of last tag batch…"),
                           lambda: self.preview_tags((self.tag_undo, [], False), undo=True))
        from .discovery_extras_ui import browse_classical
        menu.addAction(self.text("Browse classical tags…"), lambda: browse_classical(self))
        menu.addAction(self.text("Find exact duplicate files…"), lambda: self.run_maintenance("duplicates"))
        menu.addAction(self.text("Music locations and backup…"), self.library_settings)
        menu.exec(self.cursor().pos())

    def open_music_servers(self, *, connect=False, server_id="", album_id=""):
        self.navigate("Explore")
        self.explore_page.open_server(connect=connect, server_id=server_id, album_id=album_id)

    def open_track_album(self, track):
        if track.server_id:
            if profile := self.server_profile(track):
                self.open_music_servers(server_id=profile.id, album_id=track.remote_album)
        else:
            self.navigate("Album", self.db.edition_key(track.id))

    def server_profile(self, track):
        return self.db.resolve_music_server(track.server_id)

    def server_controls(self, layout, track, *, lookup=False):
        name = label(track.server_name or self.text("Music server"), "muted")
        name.setTextFormat(Qt.TextFormat.PlainText)
        name.setWordWrap(True)
        layout.addWidget(name)
        actions = [self.online_lookup_button(track)] if lookup else []
        if track.server_id == "jamendo":
            hint = label(self.text("This Jamendo reference is saved for later access."), "muted")
            hint.setWordWrap(True)
            layout.addWidget(hint)
        else:
            if self.db.portable_server(track.server_id):
                actions.append(button(self.text("Link music server…"), lambda: self.link_music_server(track), style="flat"))
            actions.append(button(self.text("Retry server track"), lambda: self.retry_server_track(track), style="flat"))
            if track.server_id != "audius":
                actions.append(button(self.text("Sign in…"), lambda: self.retry_server_track(track, sign_in=True), style="flat"))
            if self.failed_server_key == track.id:
                actions.append(button(self.text("Play local copy…"), lambda: self.play_local_copy(track), style="flat"))
        if actions:
            layout.addWidget(ActionGrid(actions, columns=len(actions), compact=True))

    def play_local_copy(self, track):
        from .lookup import choose, fetch

        catalog = self.db

        def find(stop):
            try:
                return catalog.local_copies(track, stop)
            except DatabaseError as error:
                raise ValueError(str(error)) from None

        matches = fetch(self, "Local library", find, message="Checking the local library…")
        if not matches:
            if matches == []:
                self.notify("No matching local copy is available.")
            return
        selected = choose(self, "Play local copy…", [f"{item.title} · {item.artist}\n{item.path}" for item in matches])
        if selected is not None and self.current and self.current.id == self.failed_server_key == track.id:
            match = matches[selected]
            offset = self.position if 0 < self.position < match.duration else 0
            self.open_track(track.id, local_source=match.id, offset=offset)

    def link_music_server(self, track):
        from .portable_ui import select_server

        if profile := select_server(self, self):
            self.db.write("UPDATE portable_servers SET profile=? WHERE id=?", (profile.id, track.server_id))
            self.render()
            self.update_inspector()
            self.notify("Imported tracks linked to the music server.")

    def retry_server_track(self, track, *, sign_in=False):
        if sign_in:
            from .server_browser import sign_in as connect

            profile = self.server_profile(track)
            if profile is None or connect(self, profile) is None:
                return
        if self.current and self.current.id == track.id:
            self.open_track(track.id, offset=self.position)
        else:
            self.play_track(track.id)

    def start_server_track(self, track, offset):
        if connectivity.offline.is_set():
            self.server_failed(connectivity.OFFLINE)
            return
        if not self.engine.supports("souphttpsrc"):
            self.server_failed("Music servers require the GStreamer HTTP plug-in.")
            return
        if track.server_id == "audius":
            self.start_audius_track(track, offset)
            return
        if track.server_id == "jamendo":
            self.server_failed("This Jamendo reference is saved for later access.")
            return
        profile = self.server_profile(track)
        if profile is None:
            self.server_failed("The profile for this music server is unavailable.")
            return
        from .navidrome import bitrate_for

        self.stream_cap = bitrate_for(self.db, profile.id)
        self.server_connect_by = time.monotonic() + 12
        self.notify("Connecting to the music server…")
        if password := self.server_passwords.get(profile):
            self.open_server_stream(track, profile, password, offset)
            return
        from .server_credentials import password_for

        result = SimpleQueue()
        self.server_pending = result, track, profile, offset
        Thread(target=lambda: result.put(password_for(profile)), name="Stoctave credential store", daemon=True).start()

    def start_audius_track(self, track, offset):
        from .audius import Audius

        self.server_connect_by = time.monotonic() + 18
        self.notify("Connecting to Audius…")
        self.resolve_server_stream(track, offset, lambda: Audius.resolve(track.remote_id))

    def resolve_server_stream(self, track, offset, resolver):
        result = SimpleQueue()
        self.server_pending = result, track, None, offset

        def resolve():
            result.put(sources.resolve(resolver))

        Thread(target=resolve, name="Stoctave online stream", daemon=True).start()

    def open_server_stream(self, track, profile, password, offset):
        from .server_browser import connection_for

        client = connection_for(self, profile, password)
        kbps = self.stream_cap

        def prepare():
            return sources.server_stream(client, track, kbps)

        self.server_connect_by = time.monotonic() + 14
        self.resolve_server_stream(track, offset, prepare)

    def poll_server(self, now):
        if self.server_pending is not None:
            result, track, profile, offset = self.server_pending
            try:
                value = result.get_nowait()
            except Empty:
                pass
            else:
                self.server_pending = None
                if profile is None:
                    url, reason = value
                    if reason:
                        self.server_failed(reason)
                    elif self.engine.load_network(url, offset=offset):
                        self.server_connect_by = now + 12
                        self.notify("Opening audio from Audius…" if track.server_id == "audius" else "Opening music server audio…")
                    else:
                        self.server_failed("The source could not open this stream. Retry it or choose Next.")
                elif value:
                    self.server_passwords[profile] = value
                    self.open_server_stream(track, profile, value, offset)
                else:
                    self.server_failed("Sign in to this music server from Now Playing or Track details.")
        if self.server_connect_by is not None and now >= self.server_connect_by:
            audius = self.current and self.current.server_id == "audius"
            self.server_failed("The Audius stream timed out. Retry it or choose Next." if audius
                               else "The music server connection timed out. Retry it or choose Next.")

    def server_failed(self, reason):
        self.server_pending = self.server_connect_by = None
        self.is_playing = False
        self.engine.stop()
        self.failed_server_key = self.current.id if self.current else None
        self.notify(reason)
        self.update_transport()
        self.update_inspector()
        if self.selection == ("Track", self.failed_server_key):
            self.render()
        self.save_state()

    def open_radio(self):
        from .radio import ask_station

        if not self.engine.supports("souphttpsrc"):
            self.notify("Internet radio requires the GStreamer HTTP plug-in.")
            return
        if (key := ask_station(self)) is not None:
            self.play_track(key)

    def start_radio(self):
        if connectivity.offline.is_set():
            self.radio_retry_at = self.radio_start_by = None
            self.is_playing = False
            self.notify(connectivity.OFFLINE)
            self.update_transport()
            return

        self.radio_retry_at = None
        self.radio_start_by = time.monotonic() + 14
        self.notify("Connecting to the station…")
        if self.radio_index >= len(self.radio_urls):
            if self.radio_discovery_id:
                self.resolve_radio(refresh=True)
            else:
                self.radio_failed("This station needs a stream address. Edit it from the station menu.", True)
            return
        url = self.radio_urls[self.radio_index]
        if sources.needs_inspection(url, self.radio_probe):
            self.resolve_radio(url)
        else:
            self.play_radio_url(url)

    def resolve_radio(self, url="", *, refresh=False):
        from .online import online_client

        client = online_client(self) if refresh else None

        result = SimpleQueue()
        self.radio_pending = result
        directory_id = self.radio_discovery_id
        inspect = self.radio_probe
        self.radio_probe = False
        tried = self.radio_tried.copy()
        if inspect and self.radio_metadata:
            # An extensionless address may be a playlist or a direct stream.
            # Allow the same direct URL once without ICY framing.
            tried.discard(url)
            self.radio_metadata = False
        if refresh:
            self.radio_rechecked = True

        def resolve():
            try:
                remaining = sources.station_choices(client, directory_id, url, inspect, tried)
                result.put((remaining, "No alternative stream is available for this station."))
            except (OSError, ValueError) as error:
                reason = str(error) if isinstance(error, ValueError) else "The station server could not be reached."
                result.put(([], reason))

        Thread(target=resolve, name="Stoctave station URL", daemon=True).start()

    def poll_radio(self):
        if self.radio_pending is None:
            return
        try:
            urls, reason = self.radio_pending.get_nowait()
        except Empty:
            return
        self.radio_pending = None
        if urls:
            self.radio_urls[self.radio_index:self.radio_index + 1] = urls
            self.play_radio_url(urls[0])
        else:
            self.radio_failed(reason, True)

    def play_radio_url(self, url):
        self.radio_tried.add(url)
        self.radio_start_by = time.monotonic() + 14
        if not self.engine.load_stream(url, metadata=self.radio_metadata):
            self.radio_failed("The station could not start.")

    def radio_failed(self, reason, permanent=False, probe=False):
        self.radio_pending = None
        self.engine.stop()
        self.radio_start_by = None
        has_alternate = self.radio_index + 1 < len(self.radio_urls)
        refresh = permanent and not probe and not has_alternate and self.radio_discovery_id and not self.radio_rechecked
        if self.radio_retries < 2 and (has_alternate or refresh or not permanent or probe):
            if has_alternate or refresh:
                self.radio_index += 1
            elif probe:
                self.radio_probe = True
            else:
                # Some relays advertise malformed ICY or reject metadata requests.
                self.radio_metadata = False
            self.radio_retry_at = time.monotonic() + (1, 3)[self.radio_retries]
            self.radio_retries += 1
            self.notify("Trying another stream address…" if has_alternate or refresh or probe
                        else "Station interrupted. Reconnecting…")
        else:
            self.radio_retry_at = None
            self.is_playing = False
            self.update_transport()
            self.notify(self.text(reason) + " " + self.text("Retry it or choose Next."))
        self.save_state()

    def save_radio_station(self, key):
        track = self.db.track(key)
        if not track or not track.live:
            return
        value, accepted = QInputDialog.getText(self, self.text("Save station"), self.text("Station name"), text=track.title)
        if not accepted:
            return
        self.db.station(track.path, " ".join(value.split())[:150] or track.title, saved=True)
        self.reload_current()
        self.notify("Station saved.")

    def unsave_station(self, key):
        self.db.write("UPDATE radio_stations SET saved=0,favorite=0 WHERE id=?", (-key,))
        self.reload_current()
        if self.explore_page:
            self.explore_page.refresh_local()

    def edit_station_address(self, track):
        from .radio import edit_station

        if edit_station(self, track):
            self.reload_current()
            if self.explore_page:
                self.explore_page.refresh_local()
            self.render()
            self.notify("Station saved.")

    def bookmark_radio(self):
        if self.current and self.current.live and self.radio_now[0]:
            self.db.write("INSERT INTO radio_bookmarks(station,title,artist,heard_at) VALUES(?,?,?,?)",
                          (-self.current.id, *self.radio_now, time.time_ns()))
            self.notify("Reported song bookmarked.")

    def pick_files(self):
        from .library import AUDIO
        extensions = " ".join("*" + extension for extension in sorted(AUDIO | {".cue"}))
        filters = self.text("Audio files ({extensions});;All files (*)").format(extensions=extensions)
        paths, _ = QFileDialog.getOpenFileNames(self, self.text("Add audio files"), "", filters)
        if paths:
            self.import_paths(paths)

    def pick_play_file(self):
        from .library import AUDIO
        extensions = " ".join("*" + extension for extension in sorted(AUDIO))
        filters = self.text("Audio files ({extensions})").format(extensions=extensions)
        path, _ = QFileDialog.getOpenFileName(self, self.text("Play file…"), "", filters)
        if path:
            self.play_file(path)

    def play_file(self, path):
        file = Path(path).resolve()

        def play_indexed_file():
            ids = self.db.file_track_ids(str(file))
            if len(ids) == 1:
                self.play_track(ids[0])
            elif ids:
                self.play_collection(ids)

        self.import_paths([str(file)], play_indexed_file)

    def pick_folder(self):
        directory = QFileDialog.getExistingDirectory(self, self.text("Add a music folder"))
        if directory:
            self.add_root(directory)

    def add_root(self, directory):
        path = str(Path(directory).resolve())
        self.db.write("INSERT OR IGNORE INTO roots(path) VALUES(?)", (path,))
        self.refresh_roots()
        self.import_paths([path])

    def refresh_roots(self):
        self.folders.set_roots(path for (path,) in self.db.query("SELECT path FROM roots"))

    def folder_changes(self, paths):
        if self.closing or self.restoring_backup:
            return
        if self.scan_thread or self.maintenance:
            self.folders.pending.update(paths)
            return
        self.import_paths(sorted(paths), reason="event")

    def rescan(self, reason="manual"):
        if self.closing or self.restoring_backup:
            return
        if self.sender() == self.rescan_timer:
            reason = "timer"
        paths = [path for (path,) in self.db.query("SELECT path FROM roots")]
        if paths:
            self.import_paths(paths, reason=reason or "manual")
        elif self.sender() != self.rescan_timer:
            self.notify("Add a music folder to use rescanning.")

    def cancel_library_work(self):
        worker = self.maintenance or self.scan_thread
        if worker:
            worker.requestInterruption()
            self.notify("Stopping library work after the current file…")

    def import_paths(self, paths, done=None, *, reason="import"):
        if self.closing:
            return
        self.pending_imports.extend(paths)
        self.scan_reasons.add(reason)
        if done:
            self.scan_callbacks.append(done)
        if self.scan_thread is None and self.maintenance is None:
            self.start_scan()

    def start_scan(self):
        paths = list(dict.fromkeys(self.pending_imports))
        self.pending_imports.clear()
        callbacks = self.scan_callbacks
        self.scan_callbacks = []
        if self.scan_reasons != {"event"}:
            self.notify("Scanning local music…")
        worker = ScanThread(self.db, paths, self, "+".join(sorted(self.scan_reasons)))
        self.scan_reasons.clear()
        self.scan_thread = worker
        if worker.reason != "event":
            worker.update.connect(lambda added, unchanged, errors: self.notify(f"Scanning local music… {added + unchanged:,} indexed"))
        worker.completed.connect(lambda result: self.scan_finished(result, callbacks))
        worker.finished.connect(self.scan_idle)
        worker.start()

    def scan_finished(self, result, callbacks):
        if self.closing:
            return
        added, unchanged, failed, errors = result
        if self.scan_thread.reason == "event" and not (added or failed or self.scan_thread.availability_changed):
            return
        self.notify(f"{added:,} updated  ·  {unchanged:,} unchanged" + (f"  ·  {failed:,} skipped" if failed else ""))
        if errors:
            self.notice_label.setToolTip("\n".join(errors))
        self.render()
        self.prepare_following()
        self.update_transport()
        if self.inspect_view == "Queue" and self.inspector.isVisible():
            self.update_inspector()
        for callback in callbacks:
            callback()

    def scan_idle(self):
        if self.scan_thread:
            self.scan_thread.deleteLater()
            self.scan_thread = None
        self.resume_library_work()

    def resume_library_work(self):
        if self.closing or self.maintenance or self.scan_thread:
            return
        if self.pending_imports:
            self.start_scan()
        elif self.folders.pending and not self.folders.debounce.isActive():
            self.folders.flush()

    def recovery_actions(self, menu, track):
        for title, action in self.track_recovery(track):
            menu.addAction(self.text(title), action)

    def recovery_controls(self, layout, track):
        path = track.cue_path or track.path
        layout.addWidget(ElidedLabel(str(Path(path).parent), "muted"))
        for title, action in self.track_recovery(track):
            layout.addWidget(button(self.text(title), action, style="flat"))

    def track_recovery(self, track):
        if not track.missing:
            return ()
        source = track.cue_path or track.path
        actions = [("Retry availability", lambda: self.import_paths([source]))]
        roots = (Path(path) for (path,) in self.db.query("SELECT path FROM roots"))
        root = max((item for item in roots if Path(source).is_relative_to(item)),
                   key=lambda item: len(item.parts), default=None)
        if root is not None:
            def locate():
                replacement = QFileDialog.getExistingDirectory(self, self.text("Choose the replacement music folder"))
                if replacement:
                    self.review_folder_relink(root, replacement)

            actions.append(("Locate folder…", locate))
        if not track.cue_path:
            actions.append(("Review replacement…", lambda: self.review_replacement(track)))
        return actions

    def review_replacement(self, track):
        target, _ = QFileDialog.getOpenFileName(self, self.text("Choose the replacement audio file"))
        if not target:
            return

        def review(preview):
            if preview is None:
                self.notify("Replacement review canceled.")
                return
            dialog = QMessageBox(self)
            dialog.setWindowTitle(self.text("Review replacement"))
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            evidence = ("The saved content hash matches." if preview.matched_hash
                        else "The audio format and duration match. Check that these are the same recording.")
            dialog.setText(f"Original\n{track.title} · {track.credit} · {clock(track.duration)}\n{track.path}\n\n"
                           f"Replacement\n{preview.title} · {preview.artist or 'Unknown artist'} · "
                           f"{clock(preview.duration)}\n{preview.target}\n\n{evidence}")
            confirm = dialog.addButton("Relink track", QMessageBox.ButtonRole.AcceptRole)
            dialog.setDefaultButton(dialog.addButton(QMessageBox.StandardButton.Cancel))
            dialog.exec()
            if dialog.clickedButton() is not confirm:
                return

            def apply(stopped, _):
                if stopped():
                    return False
                self.db.apply_relink(preview)
                return True

            def finish(relinked):
                if relinked:
                    self.render()
                    self.reload_current()
                    self.prepare_following()
                self.notify("Track relinked." if relinked else "Relinking canceled.")

            self.run_library_job(apply, "Relinking track…", finish)

        self.run_library_job(lambda stopped, _: self.db.prepare_relink(track.id, target, playback, stopped),
                             "Checking the replacement file…", review)

    def run_maintenance(self, operation):
        action, status = {
            "health": (self.db.library_health, "Checking the library index…"),
            "duplicates": (self.db.find_duplicates, "Checking files for exact duplicates…"),
            "artwork": (self.db.prune_artwork, "Pruning unused artwork…"),
            "files": (self.db.verify_files, "Checking music locations…"),
        }[operation]
        def finish(result):
            if operation == "health":
                if result:
                    fields = ("Local tracks", "Missing files", "Missing artwork", "Missing artist or album",
                              "Tracks with a known exact copy")
                    report = "\n".join(f"{self.text(name)}   {count:,}" for name, count in zip(fields, result))
                    QMessageBox.information(self, self.text("Library health"), report + "\n\n" + self.text(
                        "Based on the current index. Use Find exact duplicate files to refresh and review matches."))
            elif operation == "duplicates":
                self.navigate("Duplicates")
                self.notify(f"{result:,} files have an exact copy in the library.")
            elif operation == "files":
                self.navigate("Missing")
                self.notify(f"Updated availability for {result:,} files.")
            else:
                count, total = result
                self.notify(f"Removed {count:,} unused covers  ·  {total / 1048576:.1f} MiB freed.")

        self.run_library_job(lambda stopped, _: action(stopped), status, finish)

    def review_folder_relink(self, original, replacement):
        def review(preview):
            if preview is None:
                self.notify(self.text("Relinking canceled."))
                return
            dialog = QDialog(self)
            dialog.setWindowTitle(self.text("Review folder relink"))
            dialog.resize(630, 380)
            layout = stack(dialog, margins=16, spacing=9)
            for caption, path in (("Original folder", preview.original), ("Replacement folder", preview.replacement)):
                line = label(f"{self.text(caption)}\n{path}", "strong")
                line.setWordWrap(True)
                line.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                layout.addWidget(line)
            for caption, count in (
                ("Ready to relink", len(preview.matches)),
                ("Files missing in the replacement folder", preview.missing),
                ("Conflicting or unverified matches", preview.review),
            ):
                layout.addWidget(label(f"{self.text(caption)}  ·  {count:,}"))
            if preview.matches:
                examples = QListWidget()
                for match in preview.matches[:10]:
                    item = QListWidgetItem(Path(match.original).name)
                    item.setToolTip(f"{match.original}\n→ {match.target}")
                    examples.addItem(item)
                layout.addWidget(examples, 1)
            actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
            actions.rejected.connect(dialog.reject)
            apply = actions.addButton(self.text("Apply relink"), QDialogButtonBox.ButtonRole.AcceptRole)
            apply.setEnabled(bool(preview.matches))
            actions.accepted.connect(dialog.accept)
            layout.addWidget(actions)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.run_library_job(lambda stopped, _: self.db.apply_root_relink(preview, stopped),
                                     self.text("Relinking music files…"), finish)

        def finish(result):
            changed, skipped, canceled = result
            if canceled:
                self.notify(self.text("Relinking canceled."))
                return
            self.refresh_roots()
            self.rescan("relink")
            self.render()
            self.reload_current()
            self.prepare_following()
            self.notify(f"{changed:,} {self.text('files relinked')}  ·  {skipped:,} {self.text('left for review')}")

        self.run_library_job(lambda stopped, _: self.db.prepare_root_relink(original, replacement, stopped),
                             self.text("Checking replacement folder…"), review)

    def run_library_job(self, action, status, finish):
        if self.maintenance or self.scan_thread:
            self.notify("Music maintenance is already running.")
            return
        self.notify(status)
        worker = MaintenanceThread(action, self)
        self.maintenance = worker

        def release():
            self.maintenance = None
            if not self.closing:
                if worker.error:
                    self.notify(worker.error)
                else:
                    finish(worker.result)
            worker.deleteLater()
            self.resume_library_work()

        worker.progress.connect(lambda done, total: self.notify(f"{status}  {done:,} of {total:,}"))
        worker.finished.connect(release)
        worker.start(QThread.Priority.LowPriority)

    def library_settings(self):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.text("Music locations and backup"))
        bounds = self.screen().availableGeometry()
        dialog.resize(min(self.ui_size(660), bounds.width() - 24), min(self.ui_size(470), bounds.height() - 64))
        layout = stack(dialog, margins=16, spacing=12)
        layout.addWidget(label(self.text("Music locations"), "section"))
        entries = QListWidget()
        for (path,) in self.db.query("SELECT path FROM roots ORDER BY path"):
            location = path_range(Path(path))
            available = self.db.query("SELECT 1 FROM tracks WHERE path>? AND path<? AND missing=0 LIMIT 1", location)
            offline = not available and self.db.query(
                "SELECT 1 FROM tracks WHERE path>? AND path<? AND missing=? LIMIT 1", (*location, OFFLINE))
            title = f"{path} · {self.text('Location unavailable')}" if offline else path
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            entries.addItem(item)
        entries.setMinimumHeight(self.ui_size(100))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = PageBody()
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        body.flow.addWidget(entries, 1)

        def unwatch():
            item = entries.currentItem()
            if item:
                self.db.write("DELETE FROM roots WHERE path=?", (item.data(Qt.ItemDataRole.UserRole),))
                self.refresh_roots()
                entries.takeItem(entries.currentRow())

        def relink():
            item = entries.currentItem()
            if not item:
                return
            directory = QFileDialog.getExistingDirectory(dialog, self.text("Choose the replacement music folder"))
            if directory:
                original = item.data(Qt.ItemDataRole.UserRole)
                dialog.accept()
                self.review_folder_relink(original, directory)

        body.flow.addWidget(ActionGrid([
            button(self.text("Add a folder"), self.pick_folder),
            button(self.text("Music servers…"), lambda: (dialog.accept(), self.open_music_servers())),
            button(self.text("Stop watching selected"), unwatch),
            button(self.text("Relink folder…"), relink),
            button(self.text("Missing files"), lambda: (dialog.accept(), self.navigate("Missing"))),
            button(self.text("Verify files"), lambda: (dialog.accept(), self.run_maintenance("files"))),
        ]))
        body.flow.addWidget(rule())
        automatic = CheckBox(self.text("Keep three daily library backups"))
        automatic.setChecked(self.settings.get("daily_backup", False))
        automatic.toggled.connect(self.toggle_backup)
        body.flow.addWidget(automatic)
        hint = label(self.text("Catalog and artwork only. Back up your audio files separately.") +
                     "\n" + str(self.db.directory / "backups"), "muted")
        hint.setWordWrap(True)
        hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.flow.addWidget(hint)
        body.flow.addWidget(ActionGrid([
            button(self.text("Export library backup…"), self.backup),
            button(self.text("Restore library backup…"), lambda: self.restore_backup(dialog)),
            button(self.text("Prune artwork"), lambda: (dialog.accept(), self.run_maintenance("artwork"))),
        ]))
        layout.addWidget(button(self.text("Done"), dialog.accept, style="primary"), 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()

    def backup(self):
        path, _ = QFileDialog.getSaveFileName(self, self.text("Export Stoctave backup"), "stoctave-library.zip", self.text("Stoctave backup (*.zip)"))
        if path:
            from .backup import save_archive
            self.save_state()
            self.run_library_job(lambda stopped, _: save_archive(self.db, Path(path).with_suffix(".zip"), stopped),
                                 "Saving library backup…", lambda name: self.notify(f"Backup saved to {name}"))

    def toggle_backup(self, enabled):
        self.settings["daily_backup"] = enabled
        self.save_state()
        if enabled:
            self.backup_timer.start()
            self.check_backup()
        else:
            self.backup_timer.stop()

    def check_backup(self):
        if (not self.settings.get("daily_backup") or self.closing or self.restoring_backup
                or self.maintenance or self.scan_thread):
            return
        last = self.db.setting("last_auto_backup", 0)
        if 0 <= time.time() - last < 86400:
            return
        from .backup import rotate_archive

        def saved(name):
            self.db.configure("last_auto_backup", int(time.time()))
            self.notify(f"Backup saved to {name}")

        self.run_library_job(lambda stopped, _: rotate_archive(self.db, stopped), "Saving library backup…", saved)

    def restore_backup(self, parent):
        from sqlite3 import DatabaseError

        from .backup import stage_archive
        from .lookup import fetch

        if self.scan_thread is not None or self.maintenance is not None:
            QMessageBox.information(parent, self.text("Music scan running"), self.text("Wait for the music scan to finish before restoring a backup."))
            return
        path, _ = QFileDialog.getOpenFileName(parent, self.text("Restore library backup"), "", self.text("Stoctave backup (*.zip)"))
        if not path:
            return

        def inspect(stop):
            stage = stage_archive(path, self.db.directory, stop.is_set)
            return stage, stage.roots()

        loaded = fetch(self, "Library backup", inspect, timeout=120, message="Validating backup and staging artwork…")
        if loaded is None:
            return
        stage, roots = loaded
        tracks = stage.catalog.query("SELECT count(*) FROM tracks")[0][0]
        playlists = stage.catalog.query("SELECT count(*) FROM playlists")[0][0]
        servers = stage.catalog.music_servers()
        remaining = {root: available for root, available in roots}
        notes = []
        while True:
            roots_text = [f"{self.text('Available' if available else 'Unavailable')} · {root}" for root, available in remaining.items()]
            servers_text = [f"{self.text('Sign in if needed')} · {server.name}" for server in servers]
            review = QMessageBox(parent)
            review.setWindowTitle(self.text("Restore library backup"))
            review.setTextFormat(Qt.TextFormat.PlainText)
            review.setText(self.text("This backup contains {tracks:,} tracks and {playlists:,} playlists.")
                           .format(tracks=tracks, playlists=playlists))
            review.setInformativeText(self.text("Replace the current library index, playlists and settings with this backup?"))
            if roots_text or servers_text or notes:
                review.setDetailedText("\n".join(roots_text + servers_text + notes))
            review.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            review.setDefaultButton(QMessageBox.StandardButton.Cancel)
            map_folder = review.addButton(self.text("Map a folder…"), QMessageBox.ButtonRole.ActionRole)
            map_folder.setEnabled(bool(remaining))
            review.exec()
            if review.clickedButton() == review.button(QMessageBox.StandardButton.Yes):
                break
            if review.clickedButton() != map_folder:
                return
            choices = sorted(remaining, key=lambda item: (remaining[item], item.casefold()))
            original, selected = QInputDialog.getItem(parent, self.text("Map a folder"), self.text("Folder from backup"), choices, 0, False)
            if not selected:
                continue
            replacement = QFileDialog.getExistingDirectory(parent, self.text("Choose the folder on this computer"))
            if not replacement:
                continue

            def remap(stop):
                try:
                    result = stage.map_root(original, replacement, stop.is_set)
                    return result, stage.roots()
                except DatabaseError as error:
                    raise ValueError(str(error)) from None

            if changed := fetch(self, "Library backup", remap, timeout=120, message="Checking replacement files…"):
                (mapped, skipped, canceled), new_roots = changed
                if not canceled:
                    remaining = dict(new_roots)
                    notes.append(self.text("{mapped} files mapped · {skipped} left at their original locations")
                                 .format(mapped=mapped, skipped=skipped))
        if self.scan_thread is not None or self.maintenance is not None:
            self.notify("Wait for music maintenance to finish before restoring a backup.")
            return
        self.restoring_backup = True
        self.folders.stop()
        self.audio_timer.stop()
        self.rescan_timer.stop()
        if self.listenbrainz:
            self.listenbrainz.stop()

        def apply(stopped, _progress):
            try:
                return stage.apply(self.db, stopped), ""
            except (OSError, ValueError, DatabaseError) as error:
                return False, str(error)

        def finish(result):
            self.restoring_backup = False
            self.audio_timer.start()
            self.rescan_timer.start()
            self.refresh_roots()
            if self.folders.roots:
                QTimer.singleShot(1000, lambda: self.rescan("restore"))
            restored, error = result
            if not restored:
                QMessageBox.warning(parent, self.text("Restore failed"), error)
                return
            self.finish_backup_restore(parent)

        self.run_library_job(apply, "Restoring library backup…", finish)

    def finish_backup_restore(self, parent):
        self.server_pending = self.server_connect_by = None
        self.server_passwords.clear()
        self.server_clients.clear()
        self.engine.stop()
        self.current = None
        self.is_playing = False
        self.state = self.db.setting("session", {})
        self.queue = PlayQueue(self.state)
        self.queue_dirty = False
        self.saved_position = self.db.setting("play_offset", self.state.get("offset", 0))
        self.position = self.saved_position
        self.settings = self.db.setting("preferences", {})
        browse.appearance_defaults(self.settings)
        self.tag_undo = []
        self.settings["daily_backup"] = self.backup_timer.isActive()
        connectivity.set_offline(self.settings.get("offline", False))
        self.album_grid = self.settings.get("album_grid", True)
        self.pins = self.db.setting("pins", [])
        self.dsp = DEFAULT_DSP | self.settings.get("dsp", {})
        self.volume = self.settings.get("volume", 74)
        self.muted = self.settings.get("muted", False)
        self.inspect_visible = self.settings.get("inspector", True)
        self.sidebar_visible = self.settings.get("sidebar", True)
        self.art.cache.clear()
        self.art.cache_bytes = 0
        self.pending_gain = None
        self.engine.configure_dsp(**self.output_dsp(self.dsp, self.settings.get("transport_spectrum", True)))
        self.engine.configure_buffer(self.settings.get("buffer_ms", 0))
        self.saved_preferences = dict(self.settings)
        self.configure_tray()
        if not self.engine.choose_device(self.settings.get("device", "")):
            self.engine.choose_device("")
        self.engine.volume(self.volume / 100, self.muted)
        parent.accept()
        self.selection = ("Home", None)
        self.history = [self.selection]
        self.history_index = 0
        self.build()
        self.render()
        self.install_shortcuts()
        track = self.db.track(self.queue.current)
        if track and not track.missing:
            self.open_track(track.id, playing=False, offset=self.saved_position)
        self.notify("Library backup restored.")

    def playlist_menu(self):
        menu = PlayerMenu(self)
        menu.addAction(self.text("New playlist…"), self.create_playlist)
        menu.addAction(self.text("New smart playlist…"), lambda: self.create_playlist(smart=True))
        menu.addAction(self.text("Import playlist…"), self.import_playlist)
        menu.exec(self.cursor().pos())

    def create_playlist(self, *, ids=(), smart=False):
        name, accepted = QInputDialog.getText(self, self.text("New playlist"), self.text("Name"))
        name = name.strip()
        if not accepted or not name:
            return
        rules = self.rule_dialog([]) if smart else None
        if smart and not rules:
            return
        key = self.db.write("INSERT INTO playlists(name,rules) VALUES (?,?)", (name, json.dumps(rules) if rules else None))
        if ids:
            self.add_to_playlist(key, ids)
        self.navigate("Playlist", key)

    def rule_dialog(self, initial):
        dialog = QDialog(self)
        dialog.setWindowTitle(self.text("Smart playlist rules"))
        form = stack(dialog, margins=15, spacing=10)
        form.addWidget(label(self.text("Include tracks that match every rule."), "muted"))
        listing = QListWidget()
        conditions = [list(rule) for rule in initial]

        def list_conditions():
            listing.clear()
            for field, operator, value in conditions:
                listing.addItem(f"{field.replace('_', ' ').title()} {operator} {value}")

        form.addWidget(listing)
        entries = QWidget()
        row = stack(entries, horizontal=True, spacing=5)
        field = ChoiceBox()
        field.addItems(sorted(RULES))
        operator = ChoiceBox()
        operator.addItems(["contains", "=", ">=", "<="])
        value = QLineEdit()
        value.setPlaceholderText(self.text("Value"))

        def add_rule():
            field_name, expression, typed = field.currentText(), operator.currentText(), value.text().strip()
            if not typed:
                return
            if field_name in ("added", "last_played"):
                try:
                    day = datetime.strptime(typed, "%Y-%m-%d")
                except ValueError:
                    QMessageBox.information(dialog, self.text("Date required"), self.text("Use YYYY-MM-DD with ≥ or ≤."))
                    return
                if expression not in (">=", "<="):
                    return
                if expression == "<=":
                    day += timedelta(days=1)
                typed = int(day.timestamp() * 1_000_000_000) - (expression == "<=")
            elif field_name in ("rate", "plays", "favorite", "duration", "bitrate", "rating") and expression != "contains":
                if not typed.isdecimal():
                    QMessageBox.information(dialog, self.text("Numeric value required"), self.text("Use a number. Duration is in milliseconds, sample rate in hertz, and date fields use Unix nanoseconds."))
                    return
                typed = int(typed)
            conditions.append([field_name, expression, typed])
            value.clear()
            list_conditions()

        for widget in (field, operator, value, button("Add rule", add_rule)):
            row.addWidget(widget)
        form.addWidget(entries)

        def remove():
            if listing.currentRow() >= 0:
                conditions.pop(listing.currentRow())
                list_conditions()

        form.addWidget(button("Remove selected rule", remove))
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        form.addWidget(actions)
        list_conditions()
        return conditions if dialog.exec() == QDialog.DialogCode.Accepted else None

    def add_to_playlist(self, key, ids):
        self.db.playlist_add(key, ids)
        self.notify(f"Added {len(ids)} {'track' if len(ids) == 1 else 'tracks'} to the playlist.")
        if self.selection == ("Playlist", key):
            self.render()

    def import_playlist(self):
        path, _ = QFileDialog.getOpenFileName(self, self.text("Import playlist"), "", "Playlists (*.stoctave.json *.m3u *.m3u8 *.pls)")
        if not path:
            return
        if Path(path).suffix.casefold() == ".json":
            from .portable_ui import open_portable

            open_portable(self, path)
            return
        try:
            files = read_playlist(path)
        except OSError as error:
            self.notify(str(error))
            return
        if not files:
            self.notify("This playlist has no supported local file entries.")
            return

        def finish():
            ids = []
            for filename in files:
                ids.extend(self.db.file_track_ids(filename))
            if ids:
                pid = self.db.write("INSERT INTO playlists(name) VALUES (?)", (Path(path).stem,))
                self.db.playlist_add(pid, ids)
                self.navigate("Playlist", pid)

        self.import_paths(files, finish)

    def export_playlist(self, key, name):
        from .portable import radio_address

        path, _ = QFileDialog.getSaveFileName(self, self.text("Export playlist"), name + ".m3u8", "M3U8 (*.m3u8);;M3U (*.m3u);;PLS (*.pls)")
        if not path:
            return
        entries = self.db.tracks(playlist=key, limit=-1)
        tracks = [track for track in entries if not track.server_id and (not track.live or radio_address(track.path))]
        omitted = len(entries) - len(tracks)
        stream_notice = (" " + self.text("{count} entries need a Stoctave playlist.").format(count=omitted)) if omitted else ""
        if not tracks and entries:
            self.notify(self.text("There are no compatible entries to export.") + stream_notice)
            return
        export = Path(path)
        if export.suffix.lower() == ".pls":
            content = ["[playlist]"]
            for i, track in enumerate(tracks, 1):
                uri = track.path if track.live else Path(track.path).as_uri()
                content.extend([f"File{i}={uri}", f"Length{i}={-1 if track.live else track.duration // 1000}"])
            content.extend([f"NumberOfEntries={len(tracks)}", "Version=2"])
        else:
            content = ["#EXTM3U"] + [track.path if track.live else Path(track.path).as_uri() for track in tracks]
        try:
            export.write_text("\n".join(content) + "\n", encoding="utf-8")
            cue_notice = " CUE entries reference their source files." if any(track.cue_path for track in tracks) else ""
            omitted_notice = (" " + self.text("{count} entries omitted. Use a Stoctave playlist to preserve them.").format(
                count=omitted)) if omitted else ""
            self.notify(f"Playlist exported to {export.name}.{cue_notice}{omitted_notice}")
        except OSError as error:
            self.notify(str(error))

    def manage_playlist(self, key):
        from .portable_ui import export_portable
        from .server_playlist_ui import export_playlist as export_server_playlist

        data = self.db.query("SELECT name,rules,folder,cover FROM playlists WHERE id=?", (key,))
        if not data:
            return
        name, rules, folder, cover = data[0]
        menu = PlayerMenu(self)

        def rename():
            renamed, accepted = QInputDialog.getText(self, self.text("Rename playlist"), self.text("Name"), text=name)
            if accepted and renamed.strip():
                self.db.write("UPDATE playlists SET name=? WHERE id=?", (renamed.strip(), key))
                self.render()

        def duplicate():
            copy = self.db.write("INSERT INTO playlists(name,rules,folder,cover) VALUES (?,?,?,?)",
                                 (name + " (copy)", rules, folder, cover))
            if not rules:
                self.db.playlist_add(copy, [item[1] for item in self.db.playlist_items(key)])
            self.navigate("Playlist", copy)

        def delete():
            question = self.text("Delete “{name}”?").format(name=name)
            if QMessageBox.question(self, self.text("Delete playlist"), question) == QMessageBox.StandardButton.Yes:
                self.db.write("DELETE FROM playlists WHERE id=?", (key,))
                self.navigate("Home")

        def edit_rules():
            changed = self.rule_dialog(json.loads(rules))
            if changed:
                self.db.write("UPDATE playlists SET rules=? WHERE id=?", (json.dumps(changed), key))
                self.render()

        def set_folder():
            name, accepted = QInputDialog.getText(self, self.text("Playlist folder"), self.text("Folder name (blank moves to the top level)"), text=folder)
            if accepted:
                self.db.write("UPDATE playlists SET folder=? WHERE id=?", (name.strip(), key))
                self.render()

        menu.addAction(self.text("Rename…"), rename)
        menu.addAction(self.text("Move to folder…"), set_folder)
        menu.addAction(self.text("Choose playlist artwork…"), lambda: self.choose_cover("playlists", key))
        if cover:
            menu.addAction(self.text("Restore default artwork"), lambda: self.apply_cover("playlists", key, ""))
        if rules:
            menu.addAction(self.text("Edit smart rules…"), edit_rules)
        else:
            menu.addAction(self.text("Reorder or remove tracks…"), lambda: self.edit_order(key, name))
            menu.addAction(self.text("Undo last saved playlist edit"), lambda: self.undo_playlist(key)).setEnabled(
                self.db.can_undo_playlist(key))
            menu.addAction(self.text("Redo last saved playlist edit"), lambda: self.undo_playlist(key, redo=True)).setEnabled(
                self.db.can_undo_playlist(key, redo=True))
        menu.addAction(self.text("Duplicate"), duplicate)
        menu.addAction(self.text("Export…"), lambda: self.export_playlist(key, name))
        menu.addAction(self.text("Export portable playlist"), lambda: export_portable(self, key, name))
        if self.db.music_servers():
            menu.addAction(self.text("Copy to music server…"), lambda: export_server_playlist(self, key, name))
        menu.addSeparator()
        menu.addAction(self.text("Delete…"), delete)
        menu.exec(self.cursor().pos())

    def edit_order(self, key, name):
        from .playlist_editor import PlaylistEditor

        dialog = QDialog(self)
        dialog.resize(520, 475)
        dialog.setWindowTitle(f"Edit {name}")
        layout = stack(dialog, margins=15, spacing=10)
        layout.addWidget(label(self.text("Drag tracks to reorder them."), "muted"))
        originals = self.db.playlist_items(key)
        descriptions = {item_id: f"{title}  ·  {artist or 'Unknown artist'}" + ("  (missing)" if missing else "")
                        for item_id, _track_id, title, artist, missing in originals}

        listing = PlaylistEditor(descriptions)
        layout.addWidget(listing, 1)
        tools = QWidget()
        row = stack(tools, horizontal=True, spacing=6)
        row.addWidget(button(self.text("Remove selected"), listing.remove))
        undo = button(self.text("Undo"), lambda: listing.restore(-1))
        redo = button(self.text("Redo"), lambda: listing.restore(1))
        undo.setEnabled(False)
        redo.setEnabled(False)
        def update_actions(back, forward):
            undo.setEnabled(back)
            redo.setEnabled(forward)

        listing.history_changed.connect(update_actions)
        row.addWidget(undo)
        row.addWidget(redo)
        row.addStretch()
        layout.addWidget(tools)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        layout.addWidget(actions)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            final = listing.order()
            expected = tuple(descriptions)
            catalog = self.db

            def commit(stop, progress):
                return catalog.playlist_reorder(key, final, remove=set(expected) - set(final), expected=expected)

            def finish(saved):
                if saved:
                    self.render()
                else:
                    self.notify("The playlist changed while it was being edited.")

            if final != expected:
                if len(expected) >= 1000 and not (self.maintenance or self.scan_thread):
                    self.run_library_job(commit, self.text("Saving playlist…"), finish)
                else:
                    try:
                        finish(commit(None, None))
                    except DatabaseError as exc:
                        self.notify(str(exc))
        dialog.deleteLater()

    def undo_playlist(self, key, *, redo=False):
        if self.db.undo_playlist(key, redo=redo):
            self.render()
            self.notify("Saved playlist edit redone." if redo else "Saved playlist edit undone.")
        else:
            self.notify("The saved playlist edit could not be redone." if redo else "The saved playlist edit could not be undone.")

    def convert_audio(self, tracks):
        from .conversion import show_converter
        show_converter(self, tracks)

    def edit_tags(self, tracks):
        if any(track.cue_path for track in tracks):
            self.notify("Edit the CUE sheet for logical track metadata, or select the source file to edit its tags.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.text("Edit audio file tags"))
        layout = stack(dialog, margins=15, spacing=10)
        desc = label(f"Edit tags for {len(tracks):,} selected tracks. Leave a field blank to keep it. "
                     "Separate artists and genres with semicolons.", "muted")
        desc.setWordWrap(True)
        layout.addWidget(desc)
        form = QFormLayout()
        entries = {}
        for key, name, field in FIELDS:
            value = getattr(tracks[0], field) if len(tracks) == 1 else ""
            if key in MULTIPLE and isinstance(value, str):
                value = value.replace(" · ", "; ")
            editor = QLineEdit(str(value or ""))
            editor.setPlaceholderText(self.text("Keep current values"))
            entries[key] = editor
            form.addRow(name, editor)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        preview = buttons.addButton("Preview changes", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def review():
            try:
                edits = validate_tags({key: field.text() for key, field in entries.items()})
            except ValueError as exc:
                QMessageBox.warning(dialog, self.text("Check tag values"), str(exc))
                return
            if not edits:
                return
            dialog.accept()
            paths = [track.path for track in tracks]
            self.run_library_job(lambda stopped, progress: prepare_tags(paths, edits, stopped, progress),
                                 "Reading current tags…", self.preview_tags)

        preview.clicked.connect(review)
        dialog.exec()

    def scan_album_gain(self, track):
        album = track.album, track.album_artist or track.artist
        if track.cue_path:
            unavailable = self.db.query("SELECT 1 FROM tracks WHERE cue_path=? AND cue_path<>'' AND missing<>0 LIMIT 1",
                                        (track.cue_path,))
            keys = self.db.file_track_ids(track.cue_path)
            found = self.db.track_map(keys)
            tracks = [found[key] for key in keys if key in found]
        else:
            unavailable = self.db.query("""SELECT 1 FROM tracks WHERE album=? AND COALESCE(NULLIF(album_artist,''),artist)=?
                AND cue_path='' AND missing<>0 LIMIT 1""", album)
            tracks = [item for item in self.db.tracks(group=("album", album), sort="album", limit=-1) if not item.cue_path]
        if unavailable:
            self.notify("Reconnect the entire album before analyzing album gain.")
            return
        self.scan_gain(tracks, album=True)

    def scan_gain(self, tracks, *, album=False):
        if self.maintenance or self.scan_thread:
            self.notify("Music maintenance is already running.")
            return
        self.pending_gain = None

        def finish(result):
            saved, cached, errors, canceled = result
            if canceled:
                self.pending_gain = tuple(track.id for track in tracks), album
            self.prepare_following()
            self.notify(f"{saved:,} measured  ·  {cached:,} cached  ·  {len(errors):,} skipped"
                        + ("  ·  canceled" if canceled else ""))
            if errors or canceled:
                report = [*(f"Updated — {path}" for path in updated), *(f"Error — {error}" for error in errors),
                          *(f"Untouched — {edit.location}" for edit in untouched)]
                dialog = QMessageBox(QMessageBox.Icon.Information, self.text("Audio tags"), summary,
                                     QMessageBox.StandardButton.Ok, self)
                dialog.setDetailedText("\n".join(report))
                dialog.exec()
        self.run_library_job(lambda stopped, progress: analyze(self.db, tracks, album, stopped, progress),
                             "Analyzing ReplayGain…", finish)

    def resume_gain(self):
        keys, album = self.pending_gain
        items = {}
        for offset in range(0, len(keys), PAGE):
            items.update(self.db.track_map(keys[offset:offset + PAGE]))
        if album and len(items) != len(keys):
            self.notify("Reconnect the entire album before analyzing album gain.")
            return
        self.scan_gain([items[key] for key in keys if key in items], album=album)

    def preview_gain_tags(self, tracks):
        def prepare(stopped, progress):
            edits, errors = [], []
            for index, track in enumerate(tracks, 1):
                if stopped():
                    break
                gains = self.db.replaygain(track.id)
                if track.cue_path or not gains or Path(track.path).suffix.lower() not in REPLAYGAIN_FORMATS:
                    errors.append(f"{Path(track.path).name}: requires cached analysis for a FLAC or Ogg Vorbis file.")
                    progress(index, len(tracks))
                    continue
                tags = {key: (format(value, unit),) for key, value, unit in (
                    ("replaygain_track_gain", gains[0], "+.2f"), ("replaygain_track_peak", gains[1], ".8f"),
                    ("replaygain_album_gain", gains[2], "+.2f"), ("replaygain_album_peak", gains[3], ".8f"),
                ) if value is not None}
                for key in ("replaygain_track_gain", "replaygain_album_gain"):
                    if key in tags:
                        tags[key] = (tags[key][0] + " dB",)
                tags["replaygain_reference_loudness"] = ("89.0 dB",)
                ready, failed, _ = prepare_tags([track.path], tags, stopped, lambda *_: None)
                edits.extend(ready)
                errors.extend(failed)
                progress(index, len(tracks))
            return edits, errors, stopped()
        self.run_library_job(prepare, "Reading current ReplayGain tags…", self.preview_tags)

    def preview_tags(self, result, *, undo=False):
        edits, errors, canceled = result
        if canceled:
            self.notify("Tag preview canceled.")
            return
        if not edits:
            self.notify("There are no tag changes to save.")
            if errors:
                self.notice_label.setToolTip("\n".join(errors[:100]))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(self.text("Undo tag changes" if undo else "Preview tag changes"))
        dialog.resize(620, 450)
        layout = stack(dialog, margins=15, spacing=10)
        layout.addWidget(label(f"{len(edits):,} files to update  ·  {len(errors):,} skipped", "strong"))
        detail = QPlainTextEdit()
        detail.setReadOnly(True)
        detail.setAccessibleName(self.text("Before and after tag values"))
        layout.addWidget(detail, 1)
        page = NumberField()
        page.setAccessibleName(self.text("Preview page"))
        page.setPrefix(self.text("Page "))
        page.setRange(1, max(1, (len(edits) + len(errors) + 49) // 50))
        page.setVisible(page.maximum() > 1)
        layout.addWidget(page)
        names = {key: text for key, text, _ in FIELDS}

        def page_text(index):
            start = (index - 1) * 50
            items = []
            for edit in edits[start:start + 50]:
                fields = [f"  {names.get(key, key)}  {'; '.join(before) or '—'} → {'; '.join(after)}"
                          for key, before, after in edit.changes]
                items.append("\n".join([str(edit.location), *fields]))
            offset = max(0, start - len(edits))
            items.extend(errors[offset:offset + 50 - len(items)])
            detail.setPlainText("\n\n".join(items))

        page.valueChanged.connect(page_text)
        page_text(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            def save(stopped, progress):
                attempted = []
                reverse = []
                result = apply_tags(edits, stopped, progress, attempted=attempted, undo=reverse)
                remaining = edits[len(attempted):]
                return *result, remaining, remaining if undo else reverse

            self.run_library_job(save, "Saving audio tags…", self.tags_saved)

    def tags_saved(self, result):
        updated, errors, canceled, untouched, reverse = result
        if updated or reverse:
            self.tag_undo = reverse
        summary = f"{len(updated):,} files updated  ·  {len(errors):,} errors  ·  {len(untouched):,} untouched" + ("  ·  canceled" if canceled else "")

        def show_result():
            self.reload_current()
            self.notify(summary)
            if errors:
                self.notice_label.setToolTip("\n".join(errors[:100]))

        if updated:
            self.import_paths(updated, show_result)
        else:
            show_result()

    def reload_current(self):
        if self.current:
            self.current = self.db.track(self.current.id)
            self.update_transport()
            self.update_inspector()

    def preferences(self):
        if self.equalizer_popup:
            self.equalizer_popup.hide()
        if self.settings_view is None:
            self.capture_page()
            self.settings_view = SettingsPage(self, NAV)
            self.display_stack.addWidget(self.settings_view)
            self.settings_view.tabs.setCurrentIndex(self.settings_tab)
        self.page_transition.clear()
        self.inspector_transition.clear()
        self.display_stack.setCurrentWidget(self.settings_view)

    def audio_preferences(self):
        self.preferences()
        self.settings_view.tabs.setCurrentWidget(self.settings_view.audio_tab)

    def toggle_equalizer(self):
        if self.dsp.get("bypass"):
            self.audio_preferences()
            return
        if self.equalizer_popup is None:
            from .equalizer import EqualizerPopup

            self.equalizer_popup = EqualizerPopup(self)
        popup = self.equalizer_popup
        if popup.isVisible():
            popup.close()
        else:
            popup.sync()
            popup.position_above_dock()
            popup.show()
            popup.preset.setFocus(Qt.FocusReason.PopupFocusReason)

    def apply_equalizer(self, bands):
        if self.dsp.get("bypass") or bands == self.dsp["bands"]:
            return
        if not self.engine.update_equalizer(bands):
            self.notify(self.text("The GStreamer equalizer plug-in is unavailable."))
            return
        self.dsp = self.dsp | {"bands": bands}
        self.settings["dsp"] = self.dsp
        if self.processing_label:
            self.processing_label.setText(self.processing_summary())

    def leave_preferences(self):
        if self.settings_view is None:
            return
        page, self.settings_view = self.settings_view, None
        self.display_stack.setCurrentWidget(self.player_view)
        self.display_stack.removeWidget(page)
        page.deleteLater()

    def set_offline(self, enabled):
        if enabled == connectivity.offline.is_set():
            return
        connectivity.set_offline(enabled)
        self.settings["offline"] = enabled
        if enabled:
            self.update_pending = self.radio_pending = self.server_pending = None
            self.radio_retry_at = self.radio_start_by = self.server_connect_by = None
            if self.current and self.current.streamed:
                self.engine.stop()
                self.is_playing = False
                self.failed_server_key = self.current.id
                self.update_transport()
                self.update_inspector()
            self.notify(connectivity.OFFLINE)
        else:
            self.notify("Networking enabled. Resume streaming when ready.")
        if self.listenbrainz:
            self.listenbrainz.silence()
            self.listenbrainz.schedule()

    def apply_preferences(self, updates, dsp, device):
        position = self.position
        previous_device = self.settings.get("device", self.engine.device) or ""
        device_changed = device != previous_device
        old_output = self.output_dsp(self.dsp, self.settings.get("transport_spectrum", True))
        new_output = self.output_dsp(dsp, updates.get("transport_spectrum", True), updates.get("visual"))
        dsp_changed = new_output != old_output
        buffer_changed = updates["buffer_ms"] != self.settings.get("buffer_ms", 0)
        if device_changed and not self.engine.choose_device(device):
            return "The selected output device is unavailable."
        try:
            if dsp_changed:
                self.engine.configure_dsp(**new_output)
            if buffer_changed:
                self.engine.configure_buffer(updates["buffer_ms"])
        except RuntimeError as error:
            if device_changed:
                self.engine.choose_device(previous_device) or self.engine.choose_device("")
            if self.current:
                self.reopen_current(playing=self.is_playing, offset=position)
            return str(error)

        appearance_changed = any(self.settings.get(key, value) != updates[key] for key, value in {
            "theme": "Dark", "accent": "", "density": "Cozy", "scale": 100, "language": "en",
            "hidden_nav": [], "waveform": True, "artwork_size": 180, "artist_banners": True,
        }.items())
        self.leave_preferences()
        auto_update_changed = updates.get("auto_update", False) and not self.settings.get("auto_update", False)
        self.dsp = dsp
        self.settings.update(updates, dsp=dsp, device=device)
        self.set_offline(self.settings.get("offline", False))
        self.notify(self.notice)
        if auto_update_changed:
            self.update_timer.start(30 * 60_000)
            QTimer.singleShot(1000, self, self.check_updates_background)
        elif not self.settings.get("auto_update", False):
            self.update_timer.stop()
        if appearance_changed:
            self.build()
            self.render()
        self.install_shortcuts()
        if (dsp_changed or device_changed or buffer_changed) and self.current:
            self.reopen_current(playing=self.is_playing, offset=position)
        elif not appearance_changed:
            self.update_spectrum(self.levels)
            self.update_inspector()
        self.apply_window_flags()
        self.configure_tray()
        self.save_state()
        return ""

    def configure_tray(self):
        wanted = self.settings.get("tray", False) or self.settings.get("close_to_tray", False)
        if wanted and QSystemTrayIcon.isSystemTrayAvailable():
            if self.tray is None:
                self.tray = QSystemTrayIcon(self.windowIcon(), self)
                self.tray.activated.connect(self.tray_activated)
            menu = PlayerMenu(self)
            menu.addAction(self.text("Show Stoctave"), self.restore_from_tray)
            menu.addSeparator()
            menu.addAction(self.text("Play / pause"), self.toggle_play)
            menu.addAction(self.text("Previous track"), self.previous)
            menu.addAction(self.text("Next track"), self.next)
            menu.addSeparator()
            menu.addAction(self.text("Quit Stoctave"), self.quit_player)
            previous = self.tray.contextMenu()
            self.tray.setContextMenu(menu)
            if previous:
                previous.deleteLater()
            self.tray.setToolTip("Stoctave")
            self.tray.setIcon(self.windowIcon())
            self.tray.show()
        elif self.tray:
            self.tray.hide()
        if self.chrome:
            self.chrome.sync()

    def can_close_to_tray(self):
        return bool(self.settings.get("close_to_tray") and self.tray and self.tray.isVisible()
                    and QSystemTrayIcon.isSystemTrayAvailable())

    def tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.restore_from_tray()

    def restore_from_tray(self):
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def quit_player(self):
        self.force_quit = True
        self.close()

    def escape(self):
        if self.settings_view:
            self.leave_preferences()
        elif self.mode:
            self.set_mode("")

    def apply_window_flags(self):
        wanted = self.settings.get("always_on_top", False) or (
            self.mode == "Mini player" and self.settings.get("mini_top", False))
        if bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) != wanted:
            visible = self.isVisible()
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, wanted)
            if visible:
                self.show()

    def shortcut_map(self):
        return {
            "Search": (lambda: self.search.setFocus(Qt.FocusReason.ShortcutFocusReason), "Ctrl+F"),
            "Add files": (self.pick_files, "Ctrl+O"),
            "Play on/off": (self.toggle_play, "Ctrl+Space"),
            "Next track": (self.next, "Ctrl+Right"),
            "Previous track": (self.previous, "Ctrl+Left"),
            "Raise volume": (lambda: self.volume_bar.setValue(self.volume + 5), "Ctrl+Up"),
            "Lower volume": (lambda: self.volume_bar.setValue(self.volume - 5), "Ctrl+Down"),
            "Show queue": (lambda: self.show_inspector("Queue"), "Ctrl+Q"),
            "Full screen": (self.toggle_fullscreen, "F11"),
            "Focus view": (self.toggle_focus, "Ctrl+Shift+F"),
        }

    def install_shortcuts(self):
        for shortcut in self.shortcut_keys:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self.shortcut_keys = []
        for key, (action, default) in self.shortcut_map().items():
            value = self.settings.get("shortcuts", {}).get(key, default)
            if value:
                self.shortcut_keys.append(QShortcut(QKeySequence(value), self, activated=action))
        self.shortcut_keys.append(QShortcut(QKeySequence("Escape"), self, activated=self.escape))
        self.media_actions = []
        for key, action in ((Qt.Key.Key_MediaTogglePlayPause, self.toggle_play),
                            (Qt.Key.Key_MediaNext, self.next), (Qt.Key.Key_MediaPrevious, self.previous)):
            shortcut = QShortcut(QKeySequence(key), self, activated=action)
            shortcut.setEnabled(not (self.windows_media and self.windows_media.ready))
            self.media_actions.append(shortcut)
            self.shortcut_keys.append(shortcut)

    def save_state(self):
        if self.restoring_backup:
            return
        if self.mode == "Mini player":
            self.settings["mini_width"] = self.width()
        settings = dict(self.settings)
        if not self.mode and not self.compact_window() and self.rail.isVisible() and self.inspector.isVisible():
            settings["panels"] = self.split.sizes()
        settings.update(volume=self.volume, muted=self.muted, inspector=self.inspect_visible, sidebar=self.sidebar_visible)
        if settings != self.saved_preferences:
            self.db.configure("preferences", settings)
            self.saved_preferences = settings
        offset = 0 if self.current and self.current.id != self.queue.current else self.position
        if self.queue_dirty:
            self.queue_save_timer.stop()
            self.db.configure("session", dict(self.queue.dump(), offset=offset))
            self.queue_dirty = False
        if offset != self.saved_position:
            self.db.configure("play_offset", offset)
            self.saved_position = offset

    def update_toolbar(self):
        if hasattr(self, "library_header"):
            duplicate = self.rail.isVisibleTo(self.split) and not set(LibraryHeader.pages).intersection(self.settings.get("hidden_nav", []))
            self.library_header.tabs.setVisible(not duplicate)
        self.tools.setMinimumHeight(max(self.tools.sizeHint().height(), min(self.ui_size(54), 62)))
        self.toolbar_settings.setVisible(not self.rail.isVisibleTo(self.split))
        self.update_search_toolbar()

    def update_search_toolbar(self):
        width = self.center.width()
        searching = bool(self.search.text().strip())
        caption = self.text("Add music") if width >= self.ui_size(550) else ""
        if self.import_button.text() != caption:
            self.import_button.setText(caption)
        self.online_search.setVisible(searching)
        online = self.text("Search online") if width >= self.ui_size(685) else ""
        if self.online_search.text() != online:
            self.online_search.setText(online)
        show_navigation = width >= self.ui_size(480 if searching else 350)
        self.back_button.setVisible(show_navigation)
        self.forward_button.setVisible(show_navigation)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "transport_grid") or self.closing:
            return
        self.update_transport_layout()
        self.update_sidebars()
        if self.equalizer_popup and self.equalizer_popup.isVisible():
            self.equalizer_popup.position_above_dock()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and getattr(self, "chrome", None):
            self.chrome.sync()

    def eventFilter(self, target, event):
        if event.type() == QEvent.Type.Resize:
            if target is getattr(self, "center", None) and hasattr(self, "online_search"):
                self.update_search_toolbar()
            if target is getattr(self, "center", None) and getattr(self, "playlist_panel", None):
                self.fit_playlist(event.size().width())
            if target is getattr(self, "inspector_scroll", None) and self.inspector_cover:
                self.inspector_cover.set_square(self.inspector_art_size(target))
        return super().eventFilter(target, event)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            self.import_paths(paths)
            event.acceptProposedAction()

    def closeEvent(self, event):
        if self.closed:
            super().closeEvent(event)
            return
        if (not self.force_quit and not self.closing and not QApplication.instance().isSavingSession()
                and self.can_close_to_tray()):
            self.save_state()
            self.hide()
            if self.settings.get("notifications", True) and not self.tray_tip_sent:
                self.tray_tip_sent = True
                self.tray.showMessage("Stoctave", self.text("Stoctave is still in the tray. Choose Quit Stoctave to close it."),
                                      QSystemTrayIcon.MessageIcon.Information, 4500)
            event.ignore()
            return
        if not self.closing:
            signal_portable_shutdown()
            self.save_state()
        self.closing = True
        self.server_pending = self.server_connect_by = self.radio_pending = None
        self.server_passwords.clear()
        self.server_clients.clear()
        if self.mpris:
            self.mpris.close()
            self.mpris = None
        if self.equalizer_popup:
            self.equalizer_popup.hide()
        self.audio_timer.stop()
        self.save_timer.stop()
        self.rescan_timer.stop()
        self.folders.stop()
        self.update_timer.stop()
        if self.listenbrainz:
            self.listenbrainz.stop()
        self.pending_imports.clear()
        self.scan_callbacks.clear()
        # A canceled local search may still be between SQLite reads. Let it
        # release the profile even if its provider page has already gone away.
        for worker, stop in self.discovery_workers:
            stop.set()
        for worker, _ in self.discovery_workers:
            worker.join(.025)
            if worker.is_alive():
                QTimer.singleShot(40, self, self.close)
                event.ignore()
                return
        self.discovery_workers.clear()
        waiting = False
        for worker in (self.waveforms.stop(), self.maintenance, self.scan_thread):
            if worker and worker.isRunning():
                if worker not in self.close_waiters:
                    self.close_waiters.add(worker)
                    worker.finished.connect(self.close)
                worker.requestInterruption()
                waiting |= worker.isRunning()
        if waiting:
            self.notify("Finishing background work before closing…")
            event.ignore()
            return
        self.close_waiters.clear()
        self.closed = True
        if self.windows_media:
            self.windows_media.close()
        if self.windows_taskbar:
            self.windows_taskbar.close()
        self.save_state()
        if self.tray:
            self.tray.hide()
        self.engine.close()
        super().closeEvent(event)



def signal_portable_shutdown():
    if sys.platform != "win32":
        return
    handle = os.environ.pop("STOCTAVE_SHUTDOWN_HANDLE", "")
    if handle.isdecimal():
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.SetEvent.argtypes = (wintypes.HANDLE,)
        kernel.SetEvent.restype = wintypes.BOOL
        kernel.SetEvent(int(handle))
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.CloseHandle(int(handle))


def smoke_test(app, file):
    """Open the native window and play an imported audio file in an isolated profile."""
    from os import environ
    from tempfile import TemporaryDirectory

    if not {"Geist", "Geist Mono"} <= register_fonts():
        return 7
    playback.Gst.init(None)
    if sys.platform == "win32" and not any(AudioEngine.supports(name) for name in ("wasapi2sink", "wasapisink")):
        return 3
    sink = playback.Gst.ElementFactory.make("fakesink")
    if sink is None:
        return 4
    sink.set_property("sync", True)
    sink.set_property("signal-handoffs", True)
    decoded_buffers = 0
    decoded_through = 0

    def count_buffer(_sink, buffer, _pad):
        nonlocal decoded_buffers, decoded_through
        decoded_buffers += 1
        if buffer.pts != playback.Gst.CLOCK_TIME_NONE:
            span = buffer.duration if buffer.duration != playback.Gst.CLOCK_TIME_NONE else 0
            decoded_through = max(decoded_through, buffer.pts + span)

    sink.connect("handoff", count_buffer)
    app.setQuitOnLastWindowClosed(False)
    with TemporaryDirectory(prefix="stoctave-smoke-") as temp:
        window = Window(Catalog(temp), AudioEngine(sink))
        window.show()

        def play_import():
            track = next(iter(window.db.tracks(limit=1)), None)
            if track is None or not track.codec or not track.duration:
                finish(5)
            else:
                window.play_collection([track.id])
                if require_media:
                    window.preferences()
                    page = window.settings_view
                    page.theme.setCurrentIndex(page.theme.findData("Light"))
                    page.choose_accent("#ad493e")
                    page.tabs.setCurrentIndex(page.tabs.count() - 1)
                    page.apply()
                    if (window.settings_view is not None or window.colors()["tint"] != "#ad493e"
                            or window.current.id != track.id or not window.is_playing):
                        finish(9)

        def finish(status):
            nonlocal exit_status
            if exit_status is not None:
                return
            exit_status = status
            if status and (report := environ.get("STOCTAVE_SMOKE_REPORT")):
                state = window.engine.wanted.value_nick
                media = window.windows_media
                info = (f"position={window.position}, max_position={max_position}, "
                        f"decoded_buffers={decoded_buffers}, decoded_ms={decoded_through // playback.Gst.MSECOND}, "
                        f"peaks={any(window.seekbar.peaks)}, "
                        f"pipeline={state}, playing={window.is_playing}, media_step={media_step}, "
                        f"media_ready={media.ready if media else None}, notice={window.notice}")
                try:
                    Path(report).write_text(info + "\n", encoding="utf-8")
                except OSError:
                    pass
            window.close()

        def check_audio():
            nonlocal reached_playback, media_step, max_position
            if exit_status is not None:
                if window.closed:
                    app.exit(exit_status)
                return
            max_position = max(max_position, window.position)
            # A short file can reach EOS before a hosted desktop samples a GUI position update.
            reached_playback |= bool(window.isVisible() and window.current
                                     and decoded_through >= 300 * playback.Gst.MSECOND)
            media = window.windows_media
            if require_media and media and media.ready is False:
                finish(8)
            elif reached_playback:
                waveform_ready = not require_waveform or any(window.seekbar.peaks)
                if not require_media:
                    if waveform_ready:
                        finish(0)
                elif media and media.ready:
                    # Exercise the message path used by the SDK while the window is minimized.
                    # Windows shell and physical button routing are covered by manual tests.
                    command = None
                    if media_step == 0 and window.is_playing:
                        window.showMinimized()
                        command = (WM_COMMAND, thumb_toggle, 0)
                    elif media_step == 1 and not window.is_playing:
                        command = (message_id, 6, 700)
                    elif media_step == 2 and 600 <= window.position <= 800:
                        command = (WM_COMMAND, thumb_toggle, 0)
                    elif media_step == 3 and window.is_playing and window.position >= 850:
                        media_step = 4
                    if media_step == 4 and waveform_ready:
                        finish(0)
                    if command:
                        if not post_message(media.hwnd, *command):
                            finish(8)
                        media_step += 1

        reached_playback = False
        max_position = 0
        exit_status = None
        require_media = sys.platform == "win32" and environ.get("STOCTAVE_REQUIRE_SMTC") == "1"
        require_waveform = require_media or file.suffix.casefold() in (".wav", ".flac")
        media_step = 0
        if require_media:
            import ctypes
            from ctypes.wintypes import BOOL, HWND, LPARAM, UINT, WPARAM
            from .windows_media import MEDIA_MESSAGE as message_id
            from .windows_taskbar import THUMB_CLICKED, THUMB_TOGGLE, WM_COMMAND
            thumb_toggle = (THUMB_CLICKED << 16) | THUMB_TOGGLE
            post_message = ctypes.windll.user32.PostMessageW
            post_message.argtypes = (HWND, UINT, WPARAM, LPARAM)
            post_message.restype = BOOL
        check = QTimer(window)
        check.timeout.connect(check_audio)
        check.start(40)
        QTimer.singleShot(20000, lambda: finish(6))
        window.import_paths([str(file.resolve())], play_import)
        return app.exec()


def main(argv=None):
    parser = argparse.ArgumentParser(description=f"{APP_NAME}, a local music player")
    parser.add_argument("--data-dir", type=Path, help="Use a separate data directory")
    parser.add_argument("--smoke-test", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("paths", nargs="*", help="Audio files or music folders to import")
    options = parser.parse_args(argv)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    app = QApplication([sys.argv[0]])
    app.setApplicationName(PROFILE_ID)
    app.setDesktopFileName("stoctave")
    app.setOrganizationName(PROFILE_ID)
    app.setApplicationDisplayName(APP_NAME)
    app.setStyle("Fusion")
    if options.smoke_test:
        return smoke_test(app, options.smoke_test)
    try:
        engine = AudioEngine()
        location = options.data_dir or Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation))
        window = Window(Catalog(location), engine)
    except Exception as error:
        QMessageBox.critical(None, f"{APP_NAME} could not start", str(error))
        return 1
    window.apply_window_flags()
    window.show()
    if options.paths:
        paths = [Path(name).expanduser().resolve() for name in options.paths]

        def play_opened_files():
            file_ids = []
            for path in paths:
                if path.is_file():
                    file_ids.extend(window.db.file_track_ids(str(path)))
            if len(file_ids) == 1:
                window.play_track(file_ids[0])
            elif file_ids:
                window.play_collection(file_ids)

        window.import_paths([str(path) for path in paths], play_opened_files)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
