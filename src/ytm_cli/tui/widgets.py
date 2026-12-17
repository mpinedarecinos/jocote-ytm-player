"""Custom pure-ASCII Textual widgets and modals for ytm-cli."""

from __future__ import annotations

from typing import Any

from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, DataTable, Input, Label, ListItem, ListView, Static

from ytm_cli.art import THEME_ORDER, THEMES, render_spectrum_bars, render_vinyl_fallback
from ytm_cli.models import PlaybackStatus, PlaylistItem, RepeatMode, Track, format_duration
from ytm_cli.stream import StreamInfo


class SmartInput(Input):
    """Input widget where Ctrl+Backspace / Alt+Backspace / Ctrl+W delete left word."""

    BINDINGS = [
        Binding("ctrl+backspace", "delete_left_word", "Delete left word", show=False),
        Binding("alt+backspace", "delete_left_word", "Delete left word", show=False),
        Binding("ctrl+w", "delete_left_word", "Delete left word", show=False),
        Binding("ctrl+delete", "delete_right_word", "Delete right word", show=False),
    ]


class TrackTable(DataTable):
    """DataTable that softly tints currently playing track rows in the active theme tone."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._playing_rows: set[int] = set()
        self._playing_fg: str = ""
        self._playing_bg: str = ""

    def set_playing_style(self, playing_rows: set[int], fg_hex: str, bg_hex: str) -> None:
        rows = set(playing_rows)
        if (rows, fg_hex, bg_hex) == (self._playing_rows, self._playing_fg, self._playing_bg):
            return
        self._playing_rows = rows
        self._playing_fg = fg_hex
        self._playing_bg = bg_hex
        self._update_count += 1
        self._clear_caches()
        self.refresh()

    def _get_row_style(self, row_index: int, base_style: Style) -> Style:
        if row_index >= 0 and row_index in self._playing_rows and self._playing_bg:
            return Style.parse(f"{self._playing_fg} on {self._playing_bg}")
        return super()._get_row_style(row_index, base_style)


class SeekRequested(Message):
    """Emitted when the user clicks on the seekable progress bar."""

    def __init__(self, seconds: float) -> None:
        super().__init__()
        self.seconds = seconds


class TransportAction(Message):
    """Emitted when a clickable transport button inside PlayerBar is pressed."""

    def __init__(self, action: str) -> None:
        super().__init__()
        self.action = action


class OpenNowPlaying(Message):
    """Emitted when the user clicks the sidebar album art preview card."""


class ProgressBarSeekable(Widget):
    """Clickable pure-ASCII progress bar with elapsed and total duration labels."""

    def __init__(self, id: str | None = None) -> None:
        super().__init__(id=id)
        self.position: float = 0.0
        self.duration: float = 0.0
        self.accent_hex: str = "#ff1744"
        self.accent2_hex: str = "#ff6d00"
        self.accent_soft: str = "#ff5277"
        self._bar_start: int = 0
        self._bar_width: int = 10

    def update_progress(
        self,
        position: float,
        duration: float,
        accent_hex: str = "#ff1744",
        accent2_hex: str = "#ff6d00",
        accent_soft: str = "#ff5277",
    ) -> None:
        self.position = max(0.0, position)
        self.duration = max(0.0, duration)
        self.accent_hex = accent_hex
        self.accent2_hex = accent2_hex
        self.accent_soft = accent_soft
        self.refresh()

    def render(self) -> Text:
        left = f"{format_duration(self.position)}  "
        right = f"  {format_duration(self.duration)}"
        total_w = max(22, self.size.width)
        bar_w = max(10, total_w - len(left) - len(right))
        self._bar_start = len(left)
        self._bar_width = bar_w

        frac = 0.0
        if self.duration > 0:
            frac = max(0.0, min(1.0, self.position / self.duration))

        eighths = int(round(frac * bar_w * 8))
        full_blocks = eighths // 8
        partial_idx = eighths % 8
        has_partial = partial_idx > 0 and full_blocks < bar_w
        unfilled = max(0, bar_w - full_blocks - (1 if has_partial else 0))

        text = Text()
        text.append(left, style=self.accent_soft)
        if full_blocks > 0:
            text.append("█" * full_blocks, style=self.accent_hex)
        if has_partial:
            partial_ch = " ▏▎▍▌▋▊▉"[partial_idx]
            text.append(partial_ch, style=f"{self.accent_hex} on #2a2a36")
        if unfilled > 0:
            text.append("░" * unfilled, style="#3a3a4a")
        text.append(right, style=self.accent_soft)
        return text

    def on_click(self, event: events.Click) -> None:
        if self.duration <= 0 or self._bar_width <= 0:
            return
        rel_x = event.x - self._bar_start
        frac = max(0.0, min(1.0, rel_x / self._bar_width))
        self.post_message(SeekRequested(frac * self.duration))


class SidebarArtCard(Vertical):
    """Compact clickable album art preview card in the sidebar."""

    def compose(self) -> ComposeResult:
        yield Static(render_vinyl_fallback(22, 10), id="sidebar-art-img")
        yield Static("No track playing", id="sidebar-art-caption")

    def set_art(self, art: Text, caption: str) -> None:
        self.query_one("#sidebar-art-img", Static).update(art)
        self.query_one("#sidebar-art-caption", Static).update(caption)

    def on_click(self, event: events.Click) -> None:
        self.post_message(OpenNowPlaying())


class PlayerBar(Widget):
    """Compact bottom transport dock with pure-ASCII controls, FFT spectrum, and seek bar."""

    def compose(self) -> ComposeResult:
        with Horizontal(id="player-top-row"):
            yield Static("[--] Ready -- Pick a mood or press / to search", id="player-track-info")
            yield Static("", id="player-codec")
            yield Static("", id="player-spectrum-mini")
        yield ProgressBarSeekable(id="player-progress")
        with Horizontal(id="player-controls-row"):
            with Horizontal(id="player-controls-left"):
                yield Button("|<", id="tb-prev", classes="tb-btn")
                yield Button(">", id="tb-toggle", classes="tb-btn -on")
                yield Button(">|", id="tb-next", classes="tb-btn")
                yield Button("SHF", id="tb-shuffle", classes="tb-btn")
                yield Button("RPT", id="tb-repeat", classes="tb-btn")
                yield Button("RAD", id="tb-radio", classes="tb-btn -on")
                yield Button("FAV", id="tb-like", classes="tb-btn")
                yield Button("+PL", id="tb-playlist", classes="tb-btn")
            with Horizontal(id="player-controls-right"):
                yield Button("VOL", id="tb-mute", classes="tb-btn")
                yield Button("-", id="tb-vdown", classes="tb-btn")
                yield Static("[====--] 80%", id="player-vol-gauge")
                yield Button("+", id="tb-vup", classes="tb-btn")
                yield Button("THM", id="tb-theme", classes="tb-btn")
                yield Button("?", id="tb-help", classes="tb-btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        mapping = {
            "tb-prev": "prev",
            "tb-toggle": "toggle_pause",
            "tb-next": "next",
            "tb-shuffle": "shuffle",
            "tb-repeat": "repeat",
            "tb-radio": "autoplay",
            "tb-like": "like",
            "tb-playlist": "add_playlist",
            "tb-mute": "mute",
            "tb-vdown": "vol_down",
            "tb-vup": "vol_up",
            "tb-theme": "theme_picker",
            "tb-help": "help",
        }
        action = mapping.get(event.button.id or "")
        if action:
            event.stop()
            self.post_message(TransportAction(action))

    def update_state(
        self,
        track: Track | None,
        status: PlaybackStatus,
        error_message: str,
        position: float,
        duration: float,
        volume: float,
        muted: bool,
        shuffle: bool,
        repeat: RepeatMode,
        autoplay: bool,
        spectrum: tuple[float, ...],
        is_fav: bool,
        stream_info: StreamInfo | None,
        accent_hex: str,
        accent2_hex: str,
        accent_soft: str = "#ff5277",
        theme_key: str = "crimson",
        playing_fg: str | None = None,
    ) -> None:
        info_widget = self.query_one("#player-track-info", Static)
        codec_widget = self.query_one("#player-codec", Static)
        spec_widget = self.query_one("#player-spectrum-mini", Static)
        progress_widget = self.query_one("#player-progress", ProgressBarSeekable)
        vol_widget = self.query_one("#player-vol-gauge", Static)

        icon_map = {
            PlaybackStatus.IDLE: ("[--]", "#8e8ea0"),
            PlaybackStatus.LOADING: ("[..]", "#ffbb33"),
            PlaybackStatus.BUFFERING: ("[..]", "#ffbb33"),
            PlaybackStatus.PLAYING: ("[>]", accent_hex),
            PlaybackStatus.PAUSED: ("[||]", "#ffffff"),
            PlaybackStatus.ERROR: ("[!]", "#ff4455"),
        }
        icon, color = icon_map.get(status, ("[--]", "#8e8ea0"))

        info = Text()
        info.append(f"{icon} ", style=f"bold {color}")
        if track is None:
            if theme_key == "miku":
                info.append("[01] ", style="bold #39c5bb")
                info.append("Ready -- Search a track or press Ctrl+F ", style="#9e9eb2")
                info.append("[CV01]", style="bold #e12885")
            else:
                info.append("Ready -- Click a result or press Ctrl+F or / to search", style="#9e9eb2")
        else:
            if is_fav:
                fav_color = "#e12885" if theme_key == "miku" else accent_hex
                info.append("* ", style=f"bold {fav_color}")
            info.append(track.title, style=f"bold {playing_fg or accent_soft}")
            info.append(f"  -  {track.artist_display}", style="#b8b8c8")
            if status == PlaybackStatus.LOADING:
                info.append("  [Loading]", style="#ffbb33")
            elif status == PlaybackStatus.BUFFERING:
                info.append("  [Buffering]", style="#ffbb33")
            elif status == PlaybackStatus.ERROR and error_message:
                short_err = error_message.splitlines()[0][:55]
                info.append(f"  [Error: {short_err}]", style="#ff5566")
        info_widget.update(info)

        if stream_info and (stream_info.ext or stream_info.abr):
            parts = []
            if stream_info.ext:
                parts.append(stream_info.ext.upper())
            if stream_info.abr:
                parts.append(f"{int(round(stream_info.abr))}k")
            codec_widget.update(f"[{' | '.join(parts)}]")
        else:
            codec_widget.update("")

        spec_widget.update(
            render_spectrum_bars(
                spectrum,
                primary_hex=accent_hex,
                secondary_hex=accent2_hex,
                height=1,
                active=(status == PlaybackStatus.PLAYING),
            )
        )

        progress_widget.update_progress(
            position,
            duration,
            accent_hex=accent_hex,
            accent2_hex=accent2_hex,
            accent_soft=accent_soft,
        )

        toggle_btn = self.query_one("#tb-toggle", Button)
        toggle_btn.label = "||" if status == PlaybackStatus.PLAYING else ">"
        toggle_btn.set_class(status == PlaybackStatus.PLAYING, "-on")

        self.query_one("#tb-shuffle", Button).set_class(shuffle, "-on")
        rpt_btn = self.query_one("#tb-repeat", Button)
        rpt_btn.label = "RP1" if repeat == RepeatMode.ONE else "RPT"
        rpt_btn.set_class(repeat != RepeatMode.OFF, "-on")

        self.query_one("#tb-radio", Button).set_class(autoplay, "-on")
        self.query_one("#tb-like", Button).set_class(is_fav, "-on")

        mute_btn = self.query_one("#tb-mute", Button)
        mute_btn.label = "MUT" if muted else "VOL"
        mute_btn.set_class(muted, "-on")

        vol_pct = int(round(volume * 100))
        filled_segs = int(round(volume * 6))
        gauge_str = "=" * filled_segs + "-" * (6 - filled_segs)
        vol_text = Text()
        vol_text.append("[", style="#666677")
        vol_text.append(gauge_str, style="#666677" if muted else accent_hex)
        vol_text.append(f"] {vol_pct:3d}%", style="#cccccc")
        vol_widget.update(vol_text)


class ThemePickerModal(ModalScreen[str | None]):
    """Visual 6-theme switcher with pure-ASCII color swatches."""

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
        ("q", "cancel", "Cancel"),
    ]

    def __init__(self, active_theme: str) -> None:
        super().__init__()
        self._active_theme = active_theme

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Label("Select Studio Theme", id="modal-title")
            items: list[ListItem] = []
            for key in THEME_ORDER:
                pal = THEMES[key]
                line = Text()
                line.append("[*] " if key == self._active_theme else "[ ] ", style="bold #ffffff")
                line.append("###", style=pal["accent"])
                line.append("### ", style=pal["accent2"])
                line.append(f"{pal['name']:<18}", style="bold #ffffff")
                line.append(pal["tagline"], style="#9999ad")
                items.append(ListItem(Label(line), id=f"thm-{key}"))
            yield ListView(*items, id="modal-list")
            with Horizontal(id="modal-buttons"):
                yield Button("Cancel [Esc]", id="btn-cancel")
                yield Button("Apply", id="btn-apply", variant="primary")

    def on_mount(self) -> None:
        lv = self.query_one("#modal-list", ListView)
        if self._active_theme in THEME_ORDER:
            lv.index = THEME_ORDER.index(self._active_theme)
        lv.focus()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if event.item and event.item.id and event.item.id.startswith("thm-"):
            self.dismiss(event.item.id.removeprefix("thm-"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-apply":
            lv = self.query_one("#modal-list", ListView)
            if lv.index is not None and 0 <= lv.index < len(THEME_ORDER):
                self.dismiss(THEME_ORDER[lv.index])
                return
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class HelpModal(ModalScreen[None]):
    """Pure-ASCII keyboard & mouse shortcut reference modal."""

    BINDINGS = [
        ("escape", "dismiss_modal", "Close"),
        ("?", "dismiss_modal", "Close"),
        ("q", "dismiss_modal", "Close"),
    ]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Label("Controls & Shortcuts", id="modal-title")
            yield Static(
                "\n".join(
                    [
                        "[bold]Playback (Keyboard or Click Dock Buttons)[/bold]",
                        "  Space          Play / Pause",
                        "  n / p          Next / Previous track",
                        "  <- / ->        Seek -5s / +5s (or click the progress bar)",
                        "  + / -          Volume Up / Down",
                        "  m              Mute / Unmute",
                        "  s / r / g      Toggle Shuffle / Repeat / Radio Autoplay",
                        "",
                        "[bold]Navigation, Search & Library[/bold]",
                        "  Ctrl+F / /     Jump directly to Search input (Ctrl+K also works; Esc exits)",
                        "  Backspace      Go back to previous tab / section",
                        "  1 - 6          Switch tabs (Search, Queue, Now Playing, Favs, Lists, History)",
                        "  Enter          Play highlighted item / Open album or playlist",
                        "  P (Shift+p)    Play all tracks in current view",
                        "  a / e          Play next / Append to queue",
                        "  l / Ctrl+S     Toggle favorite / Add to local playlist",
                        "  d / c          Remove from queue or playlist / Clear queue",
                        "  Shift+Up/Down  Reorder queue item",
                        "  t / T          Cycle theme / Open visual Theme Picker",
                        "  ? / q          Help / Quit",
                    ]
                )
            )
            with Horizontal(id="modal-buttons"):
                yield Button("Close [Esc]", id="btn-close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


class CreatePlaylistModal(ModalScreen[str | None]):
    """Prompt user for a new local playlist name."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Label("Create Local Playlist", id="modal-title")
            yield SmartInput(placeholder="Enter playlist name...", id="modal-input")
            with Horizontal(id="modal-buttons"):
                yield Button("Cancel", id="btn-cancel")
                yield Button("Create", id="btn-create", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#modal-input", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        name = event.value.strip()
        self.dismiss(name or None)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-create":
            name = self.query_one("#modal-input", Input).value.strip()
            self.dismiss(name or None)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class AddToPlaylistModal(ModalScreen[str | None]):
    """Choose an existing local playlist or enter a new one."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, playlists: list[PlaylistItem], track_title: str) -> None:
        super().__init__()
        self._playlists = playlists
        self._track_title = track_title

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-box"):
            yield Label(f"Add '{self._track_title}' to Playlist", id="modal-title")
            items = [ListItem(Label(p.title), id=f"pl-{idx}") for idx, p in enumerate(self._playlists)]
            yield ListView(*items, id="modal-list")
            yield SmartInput(placeholder="Or type a new playlist name...", id="modal-input")
            with Horizontal(id="modal-buttons"):
                yield Button("Cancel", id="btn-cancel")
                yield Button("Add", id="btn-add", variant="primary")

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if event.item and event.item.id and event.item.id.startswith("pl-"):
            idx = int(event.item.id.split("-", 1)[1])
            self.dismiss(self._playlists[idx].title)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        name = event.value.strip()
        if name:
            self.dismiss(name)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-add":
            typed = self.query_one("#modal-input", Input).value.strip()
            if typed:
                self.dismiss(typed)
                return
            lv = self.query_one("#modal-list", ListView)
            if lv.index is not None and 0 <= lv.index < len(self._playlists):
                self.dismiss(self._playlists[lv.index].title)
                return
            self.dismiss(None)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)
