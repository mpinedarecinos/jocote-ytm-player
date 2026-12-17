"""Interactive Textual TUI application for ytm-cli."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.widgets import (
    Button,
    ContentSwitcher,
    DataTable,
    Input,
    Label,
    ListItem,
    ListView,
    Static,
)

from ytm_cli.art import (
    THEME_ORDER,
    get_theme,
    render_album_art,
    render_miku_pixel_art,
    render_spectrum_bars,
    render_vinyl_fallback,
)
from ytm_cli.controller import PlayerController
from ytm_cli.models import (
    AlbumItem,
    ArtistItem,
    PlaybackStatus,
    PlaylistItem,
    Track,
)
from ytm_cli.storage import LibraryStorage
from ytm_cli.stream import extract_video_id
from ytm_cli.tui.widgets import (
    AddToPlaylistModal,
    CreatePlaylistModal,
    HelpModal,
    OpenNowPlaying,
    PlayerBar,
    SeekRequested,
    SidebarArtCard,
    SmartInput,
    ThemePickerModal,
    TrackTable,
    TransportAction,
)
from ytm_cli.ytmusic import YTMusicClient


class YTMApp(App[None]):
    """Full-screen compressed pure-ASCII YouTube Music terminal player."""

    TITLE = "ytm-cli"
    CSS_PATH = "styles.tcss"

    BINDINGS = [
        Binding("q", "quit_app", "Quit", priority=False),
        Binding("?", "show_help", "Help", priority=False),
        Binding("/", "focus_search", "Search", priority=False),
        Binding("ctrl+f", "jump_to_search", "Search", priority=True),
        Binding("ctrl+k", "jump_to_search", "Search", show=False, priority=True),
        Binding("space", "toggle_pause", "Play/Pause", priority=False),
        Binding("n", "next_track", "Next", priority=False),
        Binding("p", "prev_track", "Prev", priority=False),
        Binding("P", "play_all_current_view", "Play All", priority=False),
        Binding("left", "seek_back", "-5s", priority=False),
        Binding("right", "seek_forward", "+5s", priority=False),
        Binding("plus,equals_sign", "volume_up", "Vol+", priority=False),
        Binding("minus,underscore", "volume_down", "Vol-", priority=False),
        Binding("m", "toggle_mute", "Mute", priority=False),
        Binding("s", "toggle_shuffle", "Shuffle", priority=False),
        Binding("r", "cycle_repeat", "Repeat", priority=False),
        Binding("g", "toggle_autoplay", "Radio", priority=False),
        Binding("t", "cycle_theme", "Theme", priority=False),
        Binding("T", "open_theme_picker", "Themes", priority=False),
        Binding("a", "play_next_selected", "Play Next", priority=False),
        Binding("e", "enqueue_selected", "Enqueue", priority=False),
        Binding("l", "toggle_favorite", "Like", priority=False),
        Binding("ctrl+s", "add_to_playlist", "Add to List", priority=False),
        Binding("ctrl+n", "create_playlist", "New List", priority=False),
        Binding("d", "delete_selected", "Remove", priority=False),
        Binding("c", "clear_queue", "Clear Queue", priority=False),
        Binding("shift+up", "move_queue_up", "Move Up", priority=False),
        Binding("shift+down", "move_queue_down", "Move Down", priority=False),
        Binding("backspace", "nav_back", "Back", show=False, priority=False),
        Binding("escape", "go_back", "Back", priority=False),
        Binding("1", "switch_view('view-search')", "Search", show=False, priority=False),
        Binding("2", "switch_view('view-queue')", "Queue", show=False, priority=False),
        Binding("3", "switch_view('view-lyrics')", "Now Playing", show=False, priority=False),
        Binding("4", "switch_view('view-favorites')", "Favorites", show=False, priority=False),
        Binding("5", "switch_view('view-playlists')", "Playlists", show=False, priority=False),
        Binding("6", "switch_view('view-history')", "History", show=False, priority=False),
        Binding("7", "open_theme_picker", "Themes", show=False, priority=False),
    ]

    def __init__(
        self,
        controller: PlayerController | None = None,
        ytmusic: YTMusicClient | None = None,
        storage: LibraryStorage | None = None,
        initial_query: str | None = None,
        initial_track: Track | None = None,
        initial_filter: str = "songs",
    ) -> None:
        super().__init__()
        self.ytmusic = ytmusic or (controller.ytmusic if controller else YTMusicClient())
        self.storage = storage or (controller.storage if controller else LibraryStorage())
        self.controller = controller or PlayerController(
            ytmusic=self.ytmusic,
            storage=self.storage,
        )
        self.initial_query = initial_query
        self.initial_track = initial_track

        normalized_filter = (initial_filter or "songs").lower()
        self._search_filter: str = (
            normalized_filter
            if normalized_filter in {"songs", "albums", "playlists", "artists"}
            else "songs"
        )
        self._search_items: list[Track | AlbumItem | PlaylistItem | ArtistItem] = []
        self._search_drill_tracks: list[Track] | None = None
        self._search_drill_title: str = ""

        self._favorites_items: list[Track] = []
        self._favorite_ids: set[str] = {
            t.video_id for t in self.storage.list_favorites()
        }
        self._playlists_list: list[PlaylistItem] = []
        self._playlist_open_item: PlaylistItem | None = None
        self._playlist_tracks: list[Track] = []
        self._history_items: list[tuple[Track, float]] = []

        self._last_queue_sig: tuple[tuple[str, ...], int] | None = None
        self._last_track_vid: str | None = None
        self._dynamic_accent: str | None = None
        self._ui_timer: Any = None
        self._nav_history: list[str] = []

    def compose(self) -> ComposeResult:
        with Horizontal(id="app-body"):
            with Vertical(id="sidebar"):
                yield Static("[ YTM // HI-FI ]", id="brand-header")
                auth_label = "[*] LINKED" if self.ytmusic.is_authenticated else "[o] GUEST"
                yield Static(auth_label, id="auth-badge")
                pal = get_theme(self.controller.theme)
                yield ListView(
                    ListItem(Label("1 Search"), id="nav-view-search"),
                    ListItem(Label("2 Queue"), id="nav-view-queue"),
                    ListItem(Label("3 Now Playing"), id="nav-view-lyrics"),
                    ListItem(Label("4 Favorites"), id="nav-view-favorites"),
                    ListItem(Label("5 Playlists"), id="nav-view-playlists"),
                    ListItem(Label("6 History"), id="nav-view-history"),
                    ListItem(Label(f"7 Theme: {pal['name']}"), id="nav-theme-picker"),
                    id="nav-list",
                )
                yield Static(render_miku_pixel_art(), id="miku-sitter", classes="hidden")
                yield Static("", id="sidebar-spacer")
                yield SidebarArtCard(id="sidebar-art-card")

            with ContentSwitcher(initial="view-search", id="main-switcher"):
                with Vertical(id="view-search"):
                    with Horizontal(id="search-bar"):
                        yield SmartInput(
                            placeholder="Search songs, albums, playlists, artists or paste URL...",
                            id="search-input",
                        )
                        yield Button("Search", id="btn-search-go")
                    with Horizontal(id="search-toolbar"):
                        yield Button("Songs", id="flt-songs", classes="filter-btn -selected")
                        yield Button("Albums", id="flt-albums", classes="filter-btn")
                        yield Button("Playlists", id="flt-playlists", classes="filter-btn")
                        yield Button("Artists", id="flt-artists", classes="filter-btn")
                        yield Static("", id="toolbar-spacer")
                        yield Button("Play", id="btn-act-play", classes="action-btn -primary")
                        yield Button("+Q", id="btn-act-enqueue", classes="action-btn")
                        yield Button("Next", id="btn-act-next", classes="action-btn")
                        yield Button("Fav", id="btn-act-like", classes="action-btn")
                        yield Button("+PL", id="btn-act-addlist", classes="action-btn")
                    with Horizontal(id="search-drill-bar", classes="hidden"):
                        yield Button("<- Back [Esc]", id="btn-search-back", classes="action-btn")
                        yield Static("", id="search-drill-title", classes="view-title")
                        yield Button("Play All [P]", id="btn-search-play-all", classes="action-btn -primary")
                    yield Static(
                        "Type a query above and press Enter to search.",
                        id="search-empty",
                        classes="empty-state",
                    )
                    yield TrackTable(id="search-table", cursor_type="row", zebra_stripes=True)

                with Vertical(id="view-queue"):
                    with Horizontal(id="queue-action-bar"):
                        yield Static("Play Queue", classes="view-title")
                        yield Button("Jump", id="btn-q-jump", classes="action-btn -primary")
                        yield Button("Up", id="btn-q-up", classes="action-btn")
                        yield Button("Down", id="btn-q-down", classes="action-btn")
                        yield Button("Del [d]", id="btn-q-del", classes="action-btn")
                        yield Button("Clear [c]", id="btn-q-clear", classes="action-btn")
                    yield Static(
                        "Queue is empty -- search a song to start playing.",
                        id="queue-empty",
                        classes="empty-state",
                    )
                    yield TrackTable(id="queue-table", cursor_type="row", zebra_stripes=True)

                with Vertical(id="view-lyrics"):
                    with Horizontal(id="now-playing-stage"):
                        with Vertical(id="np-hero-card"):
                            yield Static(render_vinyl_fallback(34, 17), id="np-art-img")
                            yield Static("Nothing Playing", id="np-title")
                            yield Static("Select a track to start", id="np-artist")
                            yield Static("", id="np-meta")
                            yield Static("", id="np-visualizer")
                        with Vertical(id="np-lyrics-card"):
                            yield Static("Lyrics", id="lyrics-title")
                            with VerticalScroll(id="lyrics-scroll"):
                                yield Static(
                                    "Play any track to view pixelated cover art, FFT equalizer, and lyrics.",
                                    id="lyrics-body",
                                )

                with Vertical(id="view-favorites"):
                    with Horizontal(id="favorites-action-bar"):
                        yield Static("Favorites", classes="view-title")
                        yield Button("Play All [P]", id="btn-fav-play-all", classes="action-btn -primary")
                        yield Button("Refresh", id="btn-fav-refresh", classes="action-btn")
                    yield Static(
                        "No favorites yet -- press Fav or [l] on any track.",
                        id="favorites-empty",
                        classes="empty-state",
                    )
                    yield TrackTable(id="favorites-table", cursor_type="row", zebra_stripes=True)

                with Vertical(id="view-playlists"):
                    with Horizontal(id="playlists-action-bar"):
                        yield Static("Playlists", id="playlists-title", classes="view-title")
                        yield Button("+ New", id="btn-new-playlist", classes="action-btn -primary")
                        yield Button("<- Back", id="btn-pl-back", classes="action-btn hidden")
                        yield Button("Play All [P]", id="btn-pl-play-all", classes="action-btn -primary hidden")
                    yield Static(
                        "No playlists yet -- click '+ New' or press Ctrl+N.",
                        id="playlists-empty",
                        classes="empty-state",
                    )
                    yield TrackTable(id="playlists-table", cursor_type="row", zebra_stripes=True)

                with Vertical(id="view-history"):
                    with Horizontal(classes="view-header"):
                        yield Static("History", classes="view-title")
                        yield Button("Refresh", id="btn-hist-refresh", classes="action-btn")
                    yield Static(
                        "No listening history yet.",
                        id="history-empty",
                        classes="empty-state",
                    )
                    yield TrackTable(id="history-table", cursor_type="row", zebra_stripes=True)

        yield PlayerBar(id="player-bar")

    def on_mount(self) -> None:
        self._setup_tables()
        if self._search_filter != "songs":
            for b in self.query(".filter-btn"):
                b.set_class(b.id == f"flt-{self._search_filter}", "-selected")
            self._configure_search_columns(self._search_filter)
        self._apply_theme(self.controller.theme)
        self._ui_timer = self.set_interval(0.1, self._refresh_player_ui)
        self._refresh_favorites_view()
        self._refresh_playlists_view()
        self._refresh_history_view()
        self._refresh_queue_table()

        if self.initial_track is not None:
            self.controller.play_track(self.initial_track, replace_queue=True)
        if self.initial_query:
            search_input = self.query_one("#search-input", Input)
            search_input.value = self.initial_query
            self._run_search(self.initial_query)
        else:
            self.query_one("#search-input", Input).focus()

    def on_unmount(self) -> None:
        if self._ui_timer is not None:
            self._ui_timer.stop()
            self._ui_timer = None
        self.controller.shutdown()

    def _is_typing(self) -> bool:
        return isinstance(self.focused, Input)

    def on_key(self, event: events.Key) -> None:
        # Fallback for international / numpad +/- keys not already matched by BINDINGS
        if self._is_typing():
            return
        if event.key not in ("plus", "equals_sign", "minus", "underscore"):
            if event.character in ("+", "="):
                self.action_volume_up()
                event.stop()
            elif event.character in ("-", "_"):
                self.action_volume_down()
                event.stop()

    def _safe_ui_call(self, fn: Any, *args: Any, **kwargs: Any) -> None:
        try:
            self.call_from_thread(fn, *args, **kwargs)
        except RuntimeError:
            pass

    def _active_accents(self) -> tuple[str, str]:
        pal = get_theme(self.controller.theme)
        return pal["accent"], pal["accent2"]

    def _apply_theme(self, theme_key: str) -> None:
        for key in THEME_ORDER:
            cls = f"theme-{key}"
            if self.screen.has_class(cls):
                self.screen.remove_class(cls)
        self.screen.add_class(f"theme-{theme_key}")
        pal = get_theme(theme_key)
        is_miku = theme_key == "miku"
        self.query_one("#brand-header", Static).update(
            "[ 01 // MIKU ]" if is_miku else "[ YTM // HI-FI ]"
        )
        if is_miku:
            auth_txt = "[01] LINKED // CV01" if self.ytmusic.is_authenticated else "[01] GUEST // CV01"
            search_ph = "Search Vocaloid, songs, albums, artists or paste URL... [01]"
        else:
            auth_txt = "[*] LINKED" if self.ytmusic.is_authenticated else "[o] GUEST"
            search_ph = "Search songs, albums, playlists, artists or paste URL..."
        self.query_one("#auth-badge", Static).update(auth_txt)
        self.query_one("#search-input", Input).placeholder = search_ph
        self.query_one("#nav-theme-picker Label", Label).update(f"7 Theme: {pal['name']}")
        self.query_one("#miku-sitter").set_class(not is_miku, "hidden")
        if self.controller.current_track is None:
            self.query_one("#sidebar-art-card", SidebarArtCard).set_art(
                render_vinyl_fallback(22, 10, pal["accent"]),
                "[01] MIKU STAGE" if is_miku else "No track playing",
            )
            self.query_one("#np-art-img", Static).update(
                render_vinyl_fallback(34, 17, pal["accent"])
            )
            self.query_one("#np-title", Static).update(
                "Hatsune Miku [01]" if is_miku else "Nothing Playing"
            )
            self.query_one("#np-artist", Static).update(
                "CV01 Ready -- Pick a track" if is_miku else "Select a track to start"
            )
        self._sync_playing_highlights()

    def _setup_tables(self) -> None:
        self._configure_search_columns("songs")
        q_table = self.query_one("#queue-table", DataTable)
        q_table.add_columns("#", "Title", "Artist", "Duration")
        f_table = self.query_one("#favorites-table", DataTable)
        f_table.add_columns("Title", "Artist", "Album", "Duration")
        p_table = self.query_one("#playlists-table", DataTable)
        p_table.add_columns("Name", "Source", "Tracks")
        h_table = self.query_one("#history-table", DataTable)
        h_table.add_columns("Played", "Title", "Artist", "Duration")

    def _configure_search_columns(self, mode: str) -> None:
        table = self.query_one("#search-table", DataTable)
        table.clear(columns=True)
        if mode in {"songs", "tracks"}:
            table.add_columns("Title", "Artist", "Album", "Duration")
        elif mode == "albums":
            table.add_columns("Album", "Artist", "Year")
        elif mode == "playlists":
            table.add_columns("Playlist", "Author", "Tracks")
        elif mode == "artists":
            table.add_columns("Artist", "Subscribers")

    # ------------------------------------------------------------------
    # Navigation & View Switching
    # ------------------------------------------------------------------
    def _current_view_id(self) -> str:
        return self.query_one("#main-switcher", ContentSwitcher).current or "view-search"

    def action_switch_view(self, view_id: str) -> None:
        if self._is_typing():
            return
        self._activate_view(view_id)

    def _activate_view(self, view_id: str, *, record_history: bool = True) -> None:
        switcher = self.query_one("#main-switcher", ContentSwitcher)
        prev_view = self._current_view_id()
        if record_history and prev_view != view_id:
            self._nav_history.append(prev_view)
            if len(self._nav_history) > 50:
                self._nav_history = self._nav_history[-50:]
        switcher.current = view_id
        nav = self.query_one("#nav-list", ListView)
        order = [
            "view-search",
            "view-queue",
            "view-lyrics",
            "view-favorites",
            "view-playlists",
            "view-history",
        ]
        if view_id in order:
            nav.index = order.index(view_id)
        if view_id == "view-queue":
            self._refresh_queue_table()
        elif view_id == "view-favorites":
            self._refresh_favorites_view()
        elif view_id == "view-playlists":
            self._refresh_playlists_view()
        elif view_id == "view-history":
            self._refresh_history_view()
        self._sync_playing_highlights()

    def _focus_view_content(self, view_id: str) -> None:
        table_map = {
            "view-search": "#search-table",
            "view-queue": "#queue-table",
            "view-favorites": "#favorites-table",
            "view-playlists": "#playlists-table",
            "view-history": "#history-table",
        }
        table_id = table_map.get(view_id)
        if table_id:
            table = self.query_one(table_id, DataTable)
            if table.row_count > 0:
                table.focus()
            else:
                self.set_focus(None)
        elif view_id == "view-lyrics":
            self.query_one("#lyrics-scroll", VerticalScroll).focus()
        else:
            self.set_focus(None)

    def _open_queue_for_playback(self) -> None:
        self._activate_view("view-queue")
        self._last_queue_sig = (
            tuple(t.video_id for t in self.controller.queue),
            self.controller.current_index,
        )
        self._refresh_queue_table()
        q_table = self.query_one("#queue-table", TrackTable)
        if 0 <= self.controller.current_index < q_table.row_count:
            q_table.move_cursor(row=self.controller.current_index)
        if q_table.row_count > 0:
            q_table.focus()

    def _sync_playing_highlights(self) -> None:
        try:
            pal = get_theme(self.controller.theme)
            fg = pal["playing_fg"]
            bg = pal["playing_bg"]
            cur = self.controller.current_track
            cur_vid = cur.video_id if cur else None

            q_idx = self.controller.current_index
            q_rows = {q_idx} if 0 <= q_idx < len(self.controller.queue) else set()
            self.query_one("#queue-table", TrackTable).set_playing_style(q_rows, fg, bg)

            s_rows = {
                i
                for i, item in enumerate(self._search_items)
                if isinstance(item, Track) and cur_vid and item.video_id == cur_vid
            }
            self.query_one("#search-table", TrackTable).set_playing_style(s_rows, fg, bg)

            f_rows = {
                i
                for i, t in enumerate(self._favorites_items)
                if cur_vid and t.video_id == cur_vid
            }
            self.query_one("#favorites-table", TrackTable).set_playing_style(f_rows, fg, bg)

            p_rows = {
                i
                for i, t in enumerate(self._playlist_tracks)
                if self._playlist_open_item is not None and cur_vid and t.video_id == cur_vid
            }
            self.query_one("#playlists-table", TrackTable).set_playing_style(p_rows, fg, bg)

            h_rows = {
                i
                for i, (t, _) in enumerate(self._history_items)
                if cur_vid and t.video_id == cur_vid
            }
            self.query_one("#history-table", TrackTable).set_playing_style(h_rows, fg, bg)
        except NoMatches:
            return

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if event.list_view.id == "nav-list" and event.item and event.item.id:
            if event.item.id == "nav-theme-picker":
                self._open_theme_picker_modal()
                order = [
                    "view-search",
                    "view-queue",
                    "view-lyrics",
                    "view-favorites",
                    "view-playlists",
                    "view-history",
                ]
                cur = self._current_view_id()
                if cur in order:
                    event.list_view.index = order.index(cur)
                return
            view_id = event.item.id.removeprefix("nav-")
            self._activate_view(view_id)

    def on_open_now_playing(self, event: OpenNowPlaying) -> None:
        self._activate_view("view-lyrics")

    # ------------------------------------------------------------------
    # Search & Drill-down
    # ------------------------------------------------------------------
    def action_jump_to_search(self) -> None:
        if len(self.screen_stack) > 1:
            return
        self._activate_view("view-search")
        search_input = self.query_one("#search-input", Input)
        search_input.focus()
        if search_input.value:
            search_input.select_all()

    def action_focus_search(self) -> None:
        if self._is_typing():
            return
        self.action_jump_to_search()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "search-input":
            query = event.value.strip()
            if query:
                self._run_search(query)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "btn-search-go":
            query = self.query_one("#search-input", Input).value.strip()
            if query:
                self._run_search(query)
        elif bid.startswith("flt-"):
            flt = bid.removeprefix("flt-")
            self._search_filter = flt
            for b in self.query(".filter-btn"):
                b.remove_class("-selected")
            event.button.add_class("-selected")
            query = self.query_one("#search-input", Input).value.strip()
            if query:
                self._run_search(query)
        elif bid == "btn-search-back":
            self._exit_search_drill()
        elif bid == "btn-search-play-all":
            self.action_play_all_current_view()
        elif bid == "btn-act-play":
            track = self._get_highlighted_track()
            if track:
                self.controller.play_track(track, replace_queue=True)
                self._open_queue_for_playback()
        elif bid == "btn-act-enqueue":
            self._enqueue_highlighted()
        elif bid == "btn-act-next":
            self._play_next_highlighted()
        elif bid == "btn-act-like":
            self._toggle_favorite_highlighted()
        elif bid == "btn-act-addlist":
            self._open_add_to_playlist_modal()
        elif bid == "btn-q-jump":
            idx = self.query_one("#queue-table", DataTable).cursor_row
            self.controller.jump_to(idx)
        elif bid == "btn-q-up":
            self._move_queue_delta(-1)
        elif bid == "btn-q-down":
            self._move_queue_delta(1)
        elif bid == "btn-q-del":
            idx = self.query_one("#queue-table", DataTable).cursor_row
            self.controller.remove_from_queue(idx)
        elif bid == "btn-q-clear":
            self.controller.clear_queue()
        elif bid == "btn-fav-play-all":
            if self._favorites_items:
                self.controller.play_tracks(self._favorites_items, 0)
        elif bid == "btn-fav-refresh":
            self._refresh_favorites_view()
        elif bid == "btn-new-playlist":
            self._open_create_playlist_modal()
        elif bid == "btn-pl-back":
            self._playlist_open_item = None
            self._refresh_playlists_view()
        elif bid == "btn-pl-play-all":
            if self._playlist_tracks:
                self.controller.play_tracks(self._playlist_tracks, 0)
        elif bid == "btn-hist-refresh":
            self._refresh_history_view()

    def _run_search(self, query: str) -> None:
        self._search_drill_tracks = None
        self.query_one("#search-drill-bar").add_class("hidden")
        empty = self.query_one("#search-empty", Static)
        empty.update(f"Searching YouTube Music for '{query}'...")
        empty.remove_class("hidden")
        vid = extract_video_id(query)
        flt = self._search_filter

        def _worker() -> None:
            try:
                if vid:
                    track = self.ytmusic.get_track_by_id(vid)
                    self._safe_ui_call(self._apply_search_results, "songs", [track])
                    return
                if flt == "songs":
                    items: list[Any] = self.ytmusic.search_songs(query, limit=25)
                elif flt == "albums":
                    items = self.ytmusic.search_albums(query, limit=20)
                elif flt == "playlists":
                    items = self.ytmusic.search_playlists(query, limit=20)
                else:
                    items = self.ytmusic.search_artists(query, limit=20)
                self._safe_ui_call(self._apply_search_results, flt, items)
            except Exception as exc:  # noqa: BLE001
                self._safe_ui_call(self.notify, f"Search failed: {exc}", severity="error")

        threading.Thread(target=_worker, daemon=True, name="ytm-tui-search").start()

    def _apply_search_results(self, mode: str, items: list[Any]) -> None:
        self._search_items = list(items)
        self._configure_search_columns(mode)
        table = self.query_one("#search-table", DataTable)
        empty = self.query_one("#search-empty", Static)
        for item in items:
            if isinstance(item, Track):
                table.add_row(item.title, item.artist_display, item.album or "", item.duration_display)
            elif isinstance(item, AlbumItem):
                table.add_row(item.title, item.artist_display, item.year or "")
            elif isinstance(item, PlaylistItem):
                cnt = str(item.track_count) if item.track_count is not None else "?"
                table.add_row(item.title, item.author or "", cnt)
            elif isinstance(item, ArtistItem):
                table.add_row(item.name, item.subscribers or "")
        if items:
            empty.add_class("hidden")
            table.focus()
        else:
            empty.update("No results found -- try a different query or filter.")
            empty.remove_class("hidden")
        self._sync_playing_highlights()

    def _open_search_drill(self, title: str, tracks: list[Track]) -> None:
        self._search_drill_tracks = tracks
        self._search_drill_title = title
        self._search_items = list(tracks)
        self.query_one("#search-drill-title", Static).update(title)
        self.query_one("#search-drill-bar").remove_class("hidden")
        self.query_one("#search-empty", Static).set_class(bool(tracks), "hidden")
        self._configure_search_columns("tracks")
        table = self.query_one("#search-table", DataTable)
        for t in tracks:
            table.add_row(t.title, t.artist_display, t.album or "", t.duration_display)
        self._sync_playing_highlights()
        if tracks:
            table.focus()
        self._sync_playing_highlights()

    def _exit_search_drill(self) -> None:
        if self._search_drill_tracks is None:
            return
        self._search_drill_tracks = None
        self.query_one("#search-drill-bar").add_class("hidden")
        query = self.query_one("#search-input", Input).value.strip()
        if query:
            self._run_search(query)

    # ------------------------------------------------------------------
    # DataTable Row Activation & Track Selection Helpers
    # ------------------------------------------------------------------
    def _get_highlighted_track(self) -> Track | None:
        view = self._current_view_id()
        if view == "view-search":
            table = self.query_one("#search-table", DataTable)
            idx = table.cursor_row
            if 0 <= idx < len(self._search_items):
                item = self._search_items[idx]
                return item if isinstance(item, Track) else None
        elif view == "view-queue":
            table = self.query_one("#queue-table", DataTable)
            idx = table.cursor_row
            if 0 <= idx < len(self.controller.queue):
                return self.controller.queue[idx]
        elif view == "view-favorites":
            table = self.query_one("#favorites-table", DataTable)
            idx = table.cursor_row
            if 0 <= idx < len(self._favorites_items):
                return self._favorites_items[idx]
        elif view == "view-playlists" and self._playlist_open_item is not None:
            table = self.query_one("#playlists-table", DataTable)
            idx = table.cursor_row
            if 0 <= idx < len(self._playlist_tracks):
                return self._playlist_tracks[idx]
        elif view == "view-history":
            table = self.query_one("#history-table", DataTable)
            idx = table.cursor_row
            if 0 <= idx < len(self._history_items):
                return self._history_items[idx][0]
        return None

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        tid = event.data_table.id
        idx = event.cursor_row
        if tid == "search-table":
            if not (0 <= idx < len(self._search_items)):
                return
            item = self._search_items[idx]
            if isinstance(item, Track):
                if self._search_drill_tracks is not None:
                    self.controller.play_tracks(self._search_drill_tracks, start_index=idx)
                else:
                    self.controller.play_track(item, replace_queue=True)
                self._open_queue_for_playback()
            elif isinstance(item, AlbumItem):
                self._load_drill_async(lambda: self.ytmusic.get_album_tracks(item.browse_id))
            elif isinstance(item, PlaylistItem):
                self._load_drill_async(lambda: self.ytmusic.get_playlist_tracks(item.playlist_id))
            elif isinstance(item, ArtistItem):
                self._load_drill_async(lambda: self.ytmusic.get_artist_top_songs(item.browse_id))
        elif tid == "queue-table":
            self.controller.jump_to(idx)
        elif tid == "favorites-table":
            if 0 <= idx < len(self._favorites_items):
                self.controller.play_tracks(self._favorites_items, start_index=idx)
                self._open_queue_for_playback()
        elif tid == "playlists-table":
            if self._playlist_open_item is None:
                if 0 <= idx < len(self._playlists_list):
                    self._open_playlist(self._playlists_list[idx])
            else:
                if 0 <= idx < len(self._playlist_tracks):
                    self.controller.play_tracks(self._playlist_tracks, start_index=idx)
                    self._open_queue_for_playback()
        elif tid == "history-table":
            if 0 <= idx < len(self._history_items):
                self.controller.play_track(self._history_items[idx][0], replace_queue=True)
                self._open_queue_for_playback()

    def _load_drill_async(self, loader: Any) -> None:
        def _worker() -> None:
            try:
                title, tracks = loader()
                self._safe_ui_call(self._open_search_drill, title, tracks)
            except Exception as exc:  # noqa: BLE001
                self._safe_ui_call(self.notify, f"Failed to load tracks: {exc}", severity="error")

        threading.Thread(target=_worker, daemon=True, name="ytm-tui-drill").start()

    # ------------------------------------------------------------------
    # Queue, Favorites, Playlists, History, Art & Lyrics Refresh
    # ------------------------------------------------------------------
    def _refresh_queue_table(self) -> None:
        table = self.query_one("#queue-table", DataTable)
        empty = self.query_one("#queue-empty", Static)
        prev_row = table.cursor_row
        table.clear()
        for i, track in enumerate(self.controller.queue):
            marker = ">" if i == self.controller.current_index else str(i + 1)
            table.add_row(marker, track.title, track.artist_display, track.duration_display)
        empty.set_class(bool(self.controller.queue), "hidden")
        if self.controller.queue:
            target = min(max(0, prev_row), len(self.controller.queue) - 1)
            table.move_cursor(row=target)

        nav_q_label = self.query_one("#nav-view-queue Label", Label)
        q_len = len(self.controller.queue)
        nav_q_label.update(f"2 Queue ({q_len})" if q_len > 0 else "2 Queue")
        self._sync_playing_highlights()

    def _refresh_favorites_view(self) -> None:
        def _worker() -> None:
            local_favs = self.storage.list_favorites()
            seen = {t.video_id for t in local_favs}
            combined = list(local_favs)
            if self.ytmusic.is_authenticated:
                for t in self.ytmusic.get_liked_songs(limit=100):
                    if t.video_id not in seen:
                        combined.append(t)
                        seen.add(t.video_id)
            self._safe_ui_call(self._apply_favorites, combined)

        threading.Thread(target=_worker, daemon=True, name="ytm-tui-favs").start()

    def _apply_favorites(self, tracks: list[Track]) -> None:
        self._favorites_items = tracks
        self._favorite_ids = {t.video_id for t in tracks}
        table = self.query_one("#favorites-table", DataTable)
        self.query_one("#favorites-empty", Static).set_class(bool(tracks), "hidden")
        table.clear()
        for t in tracks:
            table.add_row(t.title, t.artist_display, t.album or "", t.duration_display)
        self._sync_playing_highlights()

    def _refresh_playlists_view(self) -> None:
        if self._playlist_open_item is not None:
            return

        def _worker() -> None:
            local_pls = self.storage.list_playlists()
            remote_pls = self.ytmusic.get_library_playlists(limit=50) if self.ytmusic.is_authenticated else []
            self._safe_ui_call(self._apply_playlists_list, local_pls + remote_pls)

        threading.Thread(target=_worker, daemon=True, name="ytm-tui-pls").start()

    def _apply_playlists_list(self, playlists: list[PlaylistItem]) -> None:
        self._playlists_list = playlists
        self.query_one("#playlists-title", Static).update("Playlists")
        self.query_one("#btn-pl-back").add_class("hidden")
        self.query_one("#btn-pl-play-all").add_class("hidden")
        self.query_one("#playlists-empty", Static).set_class(bool(playlists), "hidden")
        table = self.query_one("#playlists-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Name", "Source", "Tracks")
        for pl in playlists:
            src = "Local" if pl.is_local else (pl.author or "YouTube Music")
            cnt = str(pl.track_count) if pl.track_count is not None else "?"
            table.add_row(pl.title, src, cnt)
        self._sync_playing_highlights()

    def _open_playlist(self, playlist: PlaylistItem) -> None:
        self._playlist_open_item = playlist

        def _worker() -> None:
            if playlist.is_local:
                tracks = self.storage.get_playlist_tracks(playlist.title)
                title = playlist.title
            else:
                try:
                    title, tracks = self.ytmusic.get_playlist_tracks(playlist.playlist_id)
                except Exception as exc:  # noqa: BLE001
                    self._safe_ui_call(self.notify, f"Playlist load failed: {exc}", severity="error")
                    return
            self._safe_ui_call(self._apply_open_playlist, title, tracks)

        threading.Thread(target=_worker, daemon=True, name="ytm-tui-open-pl").start()

    def _apply_open_playlist(self, title: str, tracks: list[Track]) -> None:
        self._playlist_tracks = tracks
        self.query_one("#playlists-title", Static).update(f"Playlist: {title}")
        self.query_one("#btn-pl-back").remove_class("hidden")
        self.query_one("#btn-pl-play-all").remove_class("hidden")
        self.query_one("#playlists-empty", Static).set_class(bool(tracks), "hidden")
        table = self.query_one("#playlists-table", DataTable)
        table.clear(columns=True)
        table.add_columns("Title", "Artist", "Album", "Duration")
        for t in tracks:
            table.add_row(t.title, t.artist_display, t.album or "", t.duration_display)
        self._sync_playing_highlights()

    def _refresh_history_view(self) -> None:
        items = self.storage.get_history(limit=100)
        self._history_items = items
        self.query_one("#history-empty", Static).set_class(bool(items), "hidden")
        table = self.query_one("#history-table", DataTable)
        table.clear()
        for track, ts in items:
            when = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
            table.add_row(when, track.title, track.artist_display, track.duration_display)
        self._sync_playing_highlights()

    def _load_track_stage_assets(self, track: Track) -> None:
        pal = get_theme(self.controller.theme)
        self.query_one("#np-title", Static).update(track.title)
        self.query_one("#np-artist", Static).update(track.artist_display)
        self.query_one("#np-meta", Static).update(track.album or "Single")
        self.query_one("#lyrics-title", Static).update(f"Lyrics -- {track.title}")
        self.query_one("#lyrics-body", Static).update("Loading lyrics...")
        self.query_one("#sidebar-art-card", SidebarArtCard).set_art(
            render_vinyl_fallback(22, 10, pal["accent"]),
            track.title[:20],
        )

        def _art_worker() -> None:
            hero_art, accent = render_album_art(
                track.thumbnail_url,
                width=34,
                height=17,
                fallback_accent=pal["accent"],
            )
            side_art, _ = render_album_art(
                track.thumbnail_url,
                width=22,
                height=10,
                fallback_accent=accent or pal["accent"],
            )
            self._safe_ui_call(self._apply_track_art, track, hero_art, side_art, accent)

        def _lyrics_worker() -> None:
            data = self.ytmusic.get_lyrics(track.video_id)
            if data:
                body = data.lyrics
                if data.source:
                    body = f"{body}\n\n[dim]{data.source}[/dim]"
            else:
                body = "No lyrics found for this track."
            self._safe_ui_call(self._apply_lyrics, track.video_id, body)

        threading.Thread(target=_art_worker, daemon=True, name="ytm-tui-art").start()
        threading.Thread(target=_lyrics_worker, daemon=True, name="ytm-tui-lyrics").start()

    def _apply_track_art(
        self,
        track: Track,
        hero_art: Any,
        side_art: Any,
        accent: str | None,
    ) -> None:
        current = self.controller.current_track
        if current and current.video_id == track.video_id:
            self._dynamic_accent = accent
            self.query_one("#np-art-img", Static).update(hero_art)
            self.query_one("#sidebar-art-card", SidebarArtCard).set_art(
                side_art, track.title[:20]
            )

    def _apply_lyrics(self, video_id: str, body: str) -> None:
        current = self.controller.current_track
        if current and current.video_id == video_id:
            self.query_one("#lyrics-body", Static).update(body)

    # ------------------------------------------------------------------
    # Periodic UI Refresh & Transport Events
    # ------------------------------------------------------------------
    def _refresh_player_ui(self) -> None:
        if not self.is_mounted:
            return

        track = self.controller.current_track
        is_fav = (track.video_id in self._favorite_ids) if track else False
        status = self.controller.effective_status
        primary_hex, secondary_hex = self._active_accents()
        spectrum = self.controller.audio.spectrum

        try:
            bar = self.query_one("#player-bar", PlayerBar)
            if not bar.is_mounted:
                return
            bar.update_state(
                track=track,
                status=status,
                error_message=self.controller.error_message,
                position=self.controller.position,
                duration=self.controller.duration,
                volume=self.controller.audio.volume,
                muted=self.controller.audio.muted,
                shuffle=self.controller.shuffle,
                repeat=self.controller.repeat,
                autoplay=self.controller.autoplay,
                spectrum=spectrum,
                is_fav=is_fav,
                stream_info=self.controller.current_stream_info,
                accent_hex=primary_hex,
                accent2_hex=secondary_hex,
                accent_soft=get_theme(self.controller.theme)["accent_soft"],
                theme_key=self.controller.theme,
                playing_fg=get_theme(self.controller.theme)["playing_fg"],
            )

            if self._current_view_id() == "view-lyrics":
                np_viz = self.query_one("#np-visualizer", Static)
                np_viz.update(
                    render_spectrum_bars(
                        spectrum[:10],
                        primary_hex=primary_hex,
                        secondary_hex=secondary_hex,
                        height=3,
                        active=(status == PlaybackStatus.PLAYING),
                    )
                )
        except NoMatches:
            return

        q_sig = (tuple(t.video_id for t in self.controller.queue), self.controller.current_index)
        if q_sig != self._last_queue_sig:
            self._last_queue_sig = q_sig
            self._refresh_queue_table()

        cur_vid = track.video_id if track else None
        if cur_vid != self._last_track_vid:
            self._last_track_vid = cur_vid
            self._dynamic_accent = None
            self._sync_playing_highlights()
            if track is not None:
                self._load_track_stage_assets(track)
            else:
                pal = get_theme(self.controller.theme)
                is_miku = self.controller.theme == "miku"
                self.query_one("#np-title", Static).update(
                    "Hatsune Miku [01]" if is_miku else "Nothing Playing"
                )
                self.query_one("#np-artist", Static).update(
                    "CV01 Ready -- Pick a track" if is_miku else "Select a track to start"
                )
                self.query_one("#np-meta", Static).update("")
                self.query_one("#np-art-img", Static).update(render_vinyl_fallback(34, 17, pal["accent"]))
                self.query_one("#sidebar-art-card", SidebarArtCard).set_art(
                    render_vinyl_fallback(22, 10, pal["accent"]),
                    "[01] MIKU STAGE" if is_miku else "No track playing",
                )
                self.query_one("#lyrics-title", Static).update("Lyrics")
                self.query_one("#lyrics-body", Static).update(
                    "Play any track to view pixelated cover art, FFT equalizer, and lyrics."
                )

    def on_seek_requested(self, event: SeekRequested) -> None:
        self.controller.seek(event.seconds)

    def on_transport_action(self, event: TransportAction) -> None:
        act = event.action
        if act == "prev":
            self.controller.prev_track()
        elif act == "toggle_pause":
            self._toggle_play_pause()
        elif act == "next":
            self.controller.next_track()
        elif act == "shuffle":
            self.controller.toggle_shuffle()
        elif act == "repeat":
            self.controller.cycle_repeat()
        elif act == "autoplay":
            self.controller.toggle_autoplay()
        elif act == "like":
            self._toggle_favorite_highlighted()
        elif act == "add_playlist":
            self._open_add_to_playlist_modal()
        elif act == "mute":
            self.controller.toggle_mute()
        elif act == "vol_down":
            self.controller.adjust_volume(-0.05)
        elif act == "vol_up":
            self.controller.adjust_volume(0.05)
        elif act == "theme_picker":
            self._open_theme_picker_modal()
        elif act == "help":
            self.push_screen(HelpModal())

    # ------------------------------------------------------------------
    # Helper Actions & Modals (Shared between Mouse & Keyboard)
    # ------------------------------------------------------------------
    def _play_next_highlighted(self) -> None:
        track = self._get_highlighted_track()
        if track:
            self.controller.play_next(track)
            self.notify(f"Playing next: {track.title}")

    def _enqueue_highlighted(self) -> None:
        track = self._get_highlighted_track()
        if track:
            self.controller.enqueue(track)
            self.notify(f"Added to queue: {track.title}")

    def _toggle_favorite_highlighted(self) -> None:
        track = self._get_highlighted_track() or self.controller.current_track
        if not track:
            return
        fav = self.storage.toggle_favorite(track)
        if fav:
            self._favorite_ids.add(track.video_id)
            if self.ytmusic.is_authenticated:
                threading.Thread(
                    target=self.ytmusic.rate_song,
                    args=(track.video_id, "LIKE"),
                    daemon=True,
                ).start()
        else:
            self._favorite_ids.discard(track.video_id)
        self.notify(f"{'Favorited' if fav else 'Removed favorite'}: {track.title}")
        self._refresh_favorites_view()

    def _open_add_to_playlist_modal(self) -> None:
        track = self._get_highlighted_track() or self.controller.current_track
        if not track:
            return
        local_pls = self.storage.list_playlists()

        def _on_done(playlist_name: str | None) -> None:
            if playlist_name:
                self.storage.add_to_playlist(playlist_name, track)
                self.notify(f"Added '{track.title}' to '{playlist_name}'")
                self._refresh_playlists_view()

        self.push_screen(AddToPlaylistModal(local_pls, track.title), _on_done)

    def _open_create_playlist_modal(self) -> None:
        def _on_done(name: str | None) -> None:
            if name:
                self.storage.create_playlist(name)
                self.notify(f"Created playlist '{name}'")
                self._refresh_playlists_view()

        self.push_screen(CreatePlaylistModal(), _on_done)

    def _open_theme_picker_modal(self) -> None:
        def _on_done(selected: str | None) -> None:
            if selected:
                self.controller.set_theme(selected)
                self._apply_theme(selected)
                self.notify(f"Theme: {get_theme(selected)['name']}")

        self.push_screen(ThemePickerModal(self.controller.theme), _on_done)

    def _move_queue_delta(self, delta: int) -> None:
        table = self.query_one("#queue-table", DataTable)
        idx = table.cursor_row
        target = idx + delta
        if 0 <= idx < len(self.controller.queue) and 0 <= target < len(self.controller.queue):
            self.controller.move_queue_item(idx, target)
            table.move_cursor(row=target)

    # ------------------------------------------------------------------
    # Keyboard Actions (All guarded against Input focus)
    # ------------------------------------------------------------------
    def action_quit_app(self) -> None:
        if self._is_typing():
            return
        self.exit()

    def action_show_help(self) -> None:
        if self._is_typing():
            return
        self.push_screen(HelpModal())

    def _toggle_play_pause(self) -> None:
        if self.controller.audio.is_active:
            self.controller.toggle_pause()
        elif self.controller.status in (PlaybackStatus.LOADING, PlaybackStatus.BUFFERING):
            return
        elif self.controller.current_track is not None:
            self.controller.jump_to(self.controller.current_index)
        else:
            track = self._get_highlighted_track()
            if track is not None:
                self.controller.play_track(track, replace_queue=True)

    def action_toggle_pause(self) -> None:
        if self._is_typing():
            return
        self._toggle_play_pause()

    def action_next_track(self) -> None:
        if self._is_typing():
            return
        self.controller.next_track()

    def action_prev_track(self) -> None:
        if self._is_typing():
            return
        self.controller.prev_track()

    def action_seek_back(self) -> None:
        if self._is_typing():
            return
        self.controller.seek_relative(-5.0)

    def action_seek_forward(self) -> None:
        if self._is_typing():
            return
        self.controller.seek_relative(5.0)

    def action_volume_up(self) -> None:
        if self._is_typing():
            return
        self.controller.adjust_volume(0.05)

    def action_volume_down(self) -> None:
        if self._is_typing():
            return
        self.controller.adjust_volume(-0.05)

    def action_toggle_mute(self) -> None:
        if self._is_typing():
            return
        self.controller.toggle_mute()

    def action_toggle_shuffle(self) -> None:
        if self._is_typing():
            return
        self.controller.toggle_shuffle()

    def action_cycle_repeat(self) -> None:
        if self._is_typing():
            return
        self.controller.cycle_repeat()

    def action_toggle_autoplay(self) -> None:
        if self._is_typing():
            return
        self.controller.toggle_autoplay()

    def action_cycle_theme(self) -> None:
        if self._is_typing():
            return
        new_theme = self.controller.cycle_theme()
        self._apply_theme(new_theme)
        self.notify(f"Theme: {get_theme(new_theme)['name']}")

    def action_open_theme_picker(self) -> None:
        if self._is_typing():
            return
        self._open_theme_picker_modal()

    def action_play_next_selected(self) -> None:
        if self._is_typing():
            return
        self._play_next_highlighted()

    def action_enqueue_selected(self) -> None:
        if self._is_typing():
            return
        self._enqueue_highlighted()

    def action_play_all_current_view(self) -> None:
        if self._is_typing():
            return
        view = self._current_view_id()
        if view == "view-search" and self._search_drill_tracks:
            self.controller.play_tracks(self._search_drill_tracks, 0)
        elif view == "view-search":
            tracks = [t for t in self._search_items if isinstance(t, Track)]
            if tracks:
                self.controller.play_tracks(tracks, 0)
        elif view == "view-favorites" and self._favorites_items:
            self.controller.play_tracks(self._favorites_items, 0)
        elif view == "view-playlists" and self._playlist_open_item and self._playlist_tracks:
            self.controller.play_tracks(self._playlist_tracks, 0)
        elif view == "view-history" and self._history_items:
            self.controller.play_tracks([t for t, _ in self._history_items], 0)

    def action_toggle_favorite(self) -> None:
        if self._is_typing():
            return
        self._toggle_favorite_highlighted()

    def action_add_to_playlist(self) -> None:
        if self._is_typing():
            return
        self._open_add_to_playlist_modal()

    def action_create_playlist(self) -> None:
        if self._is_typing():
            return
        self._open_create_playlist_modal()

    def action_delete_selected(self) -> None:
        if self._is_typing():
            return
        view = self._current_view_id()
        if view == "view-queue":
            idx = self.query_one("#queue-table", DataTable).cursor_row
            self.controller.remove_from_queue(idx)
        elif view == "view-playlists":
            table = self.query_one("#playlists-table", DataTable)
            idx = table.cursor_row
            if self._playlist_open_item is None:
                if 0 <= idx < len(self._playlists_list):
                    pl = self._playlists_list[idx]
                    if pl.is_local:
                        self.storage.delete_playlist(pl.title)
                        self._refresh_playlists_view()
                        self.notify(f"Deleted playlist '{pl.title}'")
            elif self._playlist_open_item.is_local and 0 <= idx < len(self._playlist_tracks):
                track = self._playlist_tracks[idx]
                self.storage.remove_from_playlist(self._playlist_open_item.title, track.video_id)
                self._open_playlist(self._playlist_open_item)

    def action_clear_queue(self) -> None:
        if self._is_typing():
            return
        if self._current_view_id() == "view-queue":
            self.controller.clear_queue()

    def action_move_queue_up(self) -> None:
        if self._is_typing() or self._current_view_id() != "view-queue":
            return
        self._move_queue_delta(-1)

    def action_move_queue_down(self) -> None:
        if self._is_typing() or self._current_view_id() != "view-queue":
            return
        self._move_queue_delta(1)

    def action_nav_back(self) -> None:
        if self._is_typing() or len(self.screen_stack) > 1:
            return
        if self._nav_history:
            prev_view = self._nav_history.pop()
            self._activate_view(prev_view, record_history=False)
            self._focus_view_content(prev_view)
            return
        view = self._current_view_id()
        if view == "view-search" and self._search_drill_tracks is not None:
            self._exit_search_drill()
        elif view == "view-playlists" and self._playlist_open_item is not None:
            self._playlist_open_item = None
            self._refresh_playlists_view()

    def action_go_back(self) -> None:
        if isinstance(self.focused, Input):
            self.set_focus(None)
            return
        view = self._current_view_id()
        if view == "view-search" and self._search_drill_tracks is not None:
            self._exit_search_drill()
        elif view == "view-playlists" and self._playlist_open_item is not None:
            self._playlist_open_item = None
            self._refresh_playlists_view()
