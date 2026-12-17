"""Tests for Click CLI commands and pure-ASCII Textual TUI via Pilot."""

from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from rich.style import Style
from textual.widgets import Button, DataTable, Footer, Input, Label, Static

from ytm_cli.art import THEMES
from ytm_cli.cli import main
from ytm_cli.controller import PlayerController
from ytm_cli.models import Track
from ytm_cli.storage import LibraryStorage
from ytm_cli.stream import StreamInfo
from ytm_cli.tui.app import YTMApp
from ytm_cli.tui.widgets import HelpModal, ProgressBarSeekable, ThemePickerModal, TrackTable


def test_progress_bar_solid_block_and_shaded_track() -> None:
    bar = ProgressBarSeekable()
    # 0%
    bar.update_progress(0.0, 100.0)
    txt0 = bar.render().plain
    assert "0:00" in txt0 and "1:40" in txt0
    assert "█" not in txt0 and "░" in txt0

    # 50%
    bar.update_progress(50.0, 100.0)
    txt50 = bar.render().plain
    assert "0:50" in txt50 and "█" in txt50 and "░" in txt50

    # 100%
    bar.update_progress(100.0, 100.0)
    txt100 = bar.render().plain
    assert "1:40" in txt100 and "█" in txt100 and "░" not in txt100


def test_cli_help_doctor_theme_auth_playlists_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YTM_CLI_HOME", str(tmp_path))
    runner = CliRunner()

    res_help = runner.invoke(main, ["--help"])
    assert res_help.exit_code == 0
    assert "YouTube Music" in res_help.output

    res_doc = runner.invoke(main, ["doctor"])
    assert res_doc.exit_code == 0
    assert "[OK]" in res_doc.output
    assert "Pillow" in res_doc.output

    res_theme = runner.invoke(main, ["theme"])
    assert res_theme.exit_code == 0
    assert "Crimson Studio" in res_theme.output

    res_theme_set = runner.invoke(main, ["theme", "cyber"])
    assert res_theme_set.exit_code == 0
    assert "Cyber Neon" in res_theme_set.output

    res_auth = runner.invoke(main, ["auth", "status"])
    assert res_auth.exit_code == 0
    assert "Anonymous" in res_auth.output

    res_pl_create = runner.invoke(main, ["playlists", "create", "Roadtrip"])
    assert res_pl_create.exit_code == 0
    res_pl_list = runner.invoke(main, ["playlists", "list"])
    assert res_pl_list.exit_code == 0
    assert "Roadtrip" in res_pl_list.output

    res_hist = runner.invoke(main, ["history"])
    assert res_hist.exit_code == 0


def test_cli_search_json_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YTM_CLI_HOME", str(tmp_path))
    fake_track = Track(
        video_id="dQw4w9WgXcQ",
        title="Sample Track",
        artists=["Sample Artist"],
        album="Sample Album",
        duration_seconds=213,
    )
    with patch("ytm_cli.cli.YTMusicClient") as mock_cls:
        mock_cls.return_value.search_songs.return_value = [fake_track]
        runner = CliRunner()
        res = runner.invoke(main, ["search", "sample", "--json"])
        assert res.exit_code == 0
        payload = json.loads(res.output)
        assert payload[0]["video_id"] == "dQw4w9WgXcQ"
        assert payload[0]["title"] == "Sample Track"


@pytest.mark.asyncio
async def test_tui_pilot_ascii_no_footer_volume_keys_themes_and_modals(tmp_path: Path) -> None:
    yt = MagicMock()
    yt.is_authenticated = False
    yt.get_radio_tracks.return_value = []
    yt.get_lyrics.return_value = None
    sample_track = Track(
        video_id="abc123def45",
        title="Queen Song",
        artists=["Queen"],
        album="Greatest Hits",
        duration_seconds=240,
    )
    yt.search_songs.return_value = [sample_track]

    resolver = MagicMock()
    resolver.resolve.return_value = StreamInfo(
        video_id=sample_track.video_id,
        url="https://example.com/audio.webm",
        http_headers={},
        duration=240.0,
        abr=128.0,
        ext="opus",
        resolved_at=time.time(),
    )

    class StubAudio:
        def __init__(self) -> None:
            self.volume = 0.8
            self.muted = False
            self.paused = False
            self.is_active = False
            self.position = 0.0
            self.duration = 240.0
            self.frames_played = 0
            self.buffering = False
            self.spectrum = (0.0,) * 16
            self.on_track_end = None
            self.on_error = None

        def play(self, source, headers=None, duration=0.0, start_seconds=0.0, input_args=None) -> None:
            self.is_active = True
            self.paused = False

        def toggle_pause(self) -> bool:
            self.paused = not self.paused
            return self.paused

        def set_volume(self, vol: float) -> None:
            self.volume = max(0.0, min(1.0, float(vol)))

        def toggle_mute(self) -> bool:
            self.muted = not self.muted
            return self.muted

        def stop(self) -> None:
            self.is_active = False
            self.paused = False

        def close(self) -> None:
            self.stop()

    audio = StubAudio()
    storage = LibraryStorage(tmp_path / "lib.db")
    ctrl = PlayerController(
        ytmusic=yt,
        stream_resolver=resolver,
        audio=audio,
        storage=storage,
        settings_path=tmp_path / "settings.json",
    )

    app = YTMApp(controller=ctrl, ytmusic=yt, storage=storage)
    async with app.run_test(size=(120, 38)) as pilot:
        # Bottom Footer help bar and Quick Picks bar must not exist
        assert list(app.query(Footer).results()) == []
        assert list(app.query("#quick-picks-bar").results()) == []

        # All Buttons and nav Labels must be strictly pure ASCII (no emojis)
        for btn in app.query(Button):
            assert all(ord(c) < 128 for c in str(btn.label)), f"Non-ASCII button label: {btn.label!r}"
        for lbl in app.query("#nav-list Label"):
            txt = lbl.render().plain if hasattr(lbl.render(), "plain") else str(lbl.render())
            assert all(ord(c) < 128 for c in txt), f"Non-ASCII nav label: {txt!r}"

        # Typing -+= and shortcuts inside focused search input must NOT trigger volume or shortcuts
        await pilot.press("escape")
        await pilot.press("/")
        search_input = app.query_one("#search-input", Input)
        assert app.focused is search_input

        # Ctrl+Backspace deletes whole left word; plain Backspace deletes one character
        await pilot.press(*list("hello world test"))
        await pilot.pause(0.05)
        assert search_input.value == "hello world test"
        await pilot.press("ctrl+backspace")
        await pilot.pause(0.05)
        assert search_input.value == "hello world "
        await pilot.press("ctrl+backspace")
        await pilot.pause(0.05)
        assert search_input.value == "hello "
        await pilot.press("backspace")
        await pilot.pause(0.05)
        assert search_input.value == "hello"
        search_input.value = ""

        await pilot.press(*list("-+=queen test 123"))
        await pilot.pause(0.05)
        assert search_input.value == "-+=queen test 123"
        assert ctrl.theme == "crimson"
        assert abs(audio.volume - 0.8) < 1e-6
        assert app.is_running

        # Submit search -> populates DataTable & focuses it
        await pilot.press("enter")
        await pilot.pause(0.15)
        table = app.query_one("#search-table", DataTable)
        assert table.row_count == 1

        # Spacebar plays highlighted song when idle, then pauses and resumes
        assert audio.is_active is False
        await pilot.press("space")
        await pilot.pause(0.15)
        assert audio.is_active is True
        assert audio.paused is False

        await pilot.press("space")
        await pilot.pause(0.05)
        assert audio.paused is True

        await pilot.press("space")
        await pilot.pause(0.05)
        assert audio.paused is False

        # Clicking underlined filter tabs switches active tab cleanly
        yt.search_albums.return_value = []
        assert await pilot.click("#flt-albums", offset=(2, 0))
        await pilot.pause(0.25)
        assert app.query_one("#flt-albums").has_class("-selected")
        assert not app.query_one("#flt-songs").has_class("-selected")
        assert await pilot.click("#flt-songs", offset=(2, 0))
        await pilot.pause(0.25)
        assert app.query_one("#flt-songs").has_class("-selected")

        # Test '-' and '+'/'=' volume keys outside Input
        await pilot.press("minus")
        await pilot.pause(0.05)
        assert abs(audio.volume - 0.75) < 1e-6

        await pilot.press("plus")
        await pilot.pause(0.05)
        assert abs(audio.volume - 0.80) < 1e-6

        await pilot.press("equals_sign")
        await pilot.pause(0.05)
        assert abs(audio.volume - 0.85) < 1e-6

        # Cycle theme with 't'
        await pilot.press("t")
        await pilot.pause(0.05)
        assert ctrl.theme == "cyber"
        assert app.screen.has_class("theme-cyber")

        # Switch views 2 -> 3 -> 1
        await pilot.press("2")
        assert app.query_one("#main-switcher").current == "view-queue"
        await pilot.press("3")
        assert app.query_one("#main-switcher").current == "view-lyrics"
        await pilot.press("1")
        assert app.query_one("#main-switcher").current == "view-search"

        # Ctrl+F jumps directly to Search from another view, focuses & selects text
        await pilot.press("2")
        assert app.query_one("#main-switcher").current == "view-queue"
        await pilot.press("ctrl+f")
        await pilot.pause(0.05)
        assert app.query_one("#main-switcher").current == "view-search"
        assert app.focused is search_input
        assert search_input.selected_text == "-+=queen test 123"
        await pilot.press(*list("new query"))
        await pilot.pause(0.05)
        assert search_input.value == "new query"

        # Ctrl+K also jumps directly to Search from Now Playing view
        await pilot.press("escape")
        await pilot.press("3")
        assert app.query_one("#main-switcher").current == "view-lyrics"
        await pilot.press("ctrl+k")
        await pilot.pause(0.05)
        assert app.query_one("#main-switcher").current == "view-search"
        assert app.focused is search_input
        await pilot.press("escape")

        # Open & close HelpModal (Ctrl+F must not hijack an open modal)
        await pilot.press("?")
        await pilot.pause(0.05)
        assert isinstance(app.screen, HelpModal)
        await pilot.press("ctrl+f")
        await pilot.pause(0.05)
        assert isinstance(app.screen, HelpModal)
        await pilot.press("escape")
        await pilot.pause(0.05)
        assert not isinstance(app.screen, HelpModal)

        # Open ThemePickerModal and select Emerald Vinyl
        await pilot.press("T")
        await pilot.pause(0.05)
        assert isinstance(app.screen, ThemePickerModal)
        await pilot.press("down", "enter")
        await pilot.pause(0.05)
        assert ctrl.theme == "emerald"
        assert app.screen.has_class("theme-emerald")

        # Sleek 3-row rounded search bar & search button
        assert app.query_one("#search-bar").region.height == 3
        assert app.query_one("#search-input").region.height == 3
        assert app.query_one("#btn-search-go").region.height == 3

        # Clicking PlayerBar transport button toggles shuffle & check player bar spacing + theme color
        pb = app.query_one("#player-bar")
        top_row = app.query_one("#player-top-row")
        prog_bar = app.query_one("#player-progress", ProgressBarSeekable)
        ctrl_row = app.query_one("#player-controls-row")
        assert pb.region.height == 8
        assert prog_bar.region.y > top_row.region.y + 1
        assert ctrl_row.region.y > prog_bar.region.y + 1
        await pilot.pause(0.15)
        assert prog_bar.accent_hex == THEMES["emerald"]["accent"]

        # Switch to Hatsune Miku theme -> sitting Miku pixel art & CV01 details appear
        ctrl.set_theme("miku")
        app._apply_theme("miku")
        await pilot.pause(0.15)
        miku_w = app.query_one("#miku-sitter")
        theme_item = app.query_one("#nav-theme-picker")
        brand_txt = str(app.query_one("#brand-header", Static).render())
        assert "01 // MIKU" in brand_txt
        assert not miku_w.has_class("hidden")
        assert miku_w.region.y >= theme_item.region.y + 1
        assert miku_w.region.y + miku_w.region.height <= pb.region.y
        assert prog_bar.accent_hex == THEMES["miku"]["accent"]

        # Pressing '7' opens ThemePickerModal from sidebar menu shortcut
        await pilot.press("7")
        await pilot.pause(0.05)
        assert isinstance(app.screen, ThemePickerModal)
        await pilot.press("escape")
        await pilot.pause(0.05)

        # Cycling away from miku hides sitting Miku and restores standard brand header
        await pilot.press("t")
        await pilot.pause(0.05)
        assert miku_w.has_class("hidden")
        assert "YTM // HI-FI" in str(app.query_one("#brand-header", Static).render())

        assert ctrl.shuffle is False
        await pilot.click("#tb-shuffle")
        await pilot.pause(0.05)
        assert ctrl.shuffle is True


def test_cli_search_direct_to_tui(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YTM_CLI_HOME", str(tmp_path))
    runner = CliRunner()

    with (
        patch("ytm_cli.cli.PlayerController") as mock_ctrl_cls,
        patch("ytm_cli.cli.YTMApp") as mock_app_cls,
    ):
        res1 = runner.invoke(main, ["search"])
        assert res1.exit_code == 0
        mock_app_cls.assert_called_once_with(
            controller=mock_ctrl_cls.return_value,
            initial_query=None,
            initial_filter="songs",
        )
        mock_app_cls.return_value.run.assert_called_once()

    with (
        patch("ytm_cli.cli.PlayerController") as mock_ctrl_cls,
        patch("ytm_cli.cli.YTMApp") as mock_app_cls,
    ):
        res2 = runner.invoke(
            main,
            ["search", "miles davis", "--type", "albums", "--tui", "--theme", "miku"],
        )
        assert res2.exit_code == 0
        mock_ctrl_cls.return_value.set_theme.assert_called_once_with("miku")
        mock_app_cls.assert_called_once_with(
            controller=mock_ctrl_cls.return_value,
            initial_query="miles davis",
            initial_filter="albums",
        )
        mock_app_cls.return_value.run.assert_called_once()


@pytest.mark.asyncio
async def test_tui_playing_row_theme_tint_queue_redirect_and_backspace_nav(tmp_path: Path) -> None:
    yt = MagicMock()
    yt.is_authenticated = False
    yt.get_radio_tracks.return_value = []
    yt.get_lyrics.return_value = None
    sample_track = Track(
        video_id="xyz987uvw65",
        title="Miku Song",
        artists=["Hatsune Miku"],
        album="Digital Stars",
        duration_seconds=195,
    )
    yt.search_songs.return_value = [sample_track]

    resolver = MagicMock()
    resolver.resolve.return_value = StreamInfo(
        video_id=sample_track.video_id,
        url="https://example.com/audio.webm",
        http_headers={},
        duration=195.0,
        abr=128.0,
        ext="opus",
        resolved_at=time.time(),
    )

    class StubAudio:
        def __init__(self) -> None:
            self.volume = 0.8
            self.muted = False
            self.paused = False
            self.is_active = False
            self.position = 0.0
            self.duration = 195.0
            self.frames_played = 0
            self.buffering = False
            self.spectrum = (0.0,) * 16
            self.on_track_end = None
            self.on_error = None

        def play(self, source, headers=None, duration=0.0, start_seconds=0.0, input_args=None) -> None:
            self.is_active = True
            self.paused = False

        def toggle_pause(self) -> bool:
            self.paused = not self.paused
            return self.paused

        def set_volume(self, vol: float) -> None:
            self.volume = max(0.0, min(1.0, float(vol)))

        def toggle_mute(self) -> bool:
            self.muted = not self.muted
            return self.muted

        def stop(self) -> None:
            self.is_active = False
            self.paused = False

        def close(self) -> None:
            self.stop()

    audio = StubAudio()
    storage = LibraryStorage(tmp_path / "lib.db")
    ctrl = PlayerController(
        ytmusic=yt,
        stream_resolver=resolver,
        audio=audio,
        storage=storage,
        settings_path=tmp_path / "settings.json",
    )

    app = YTMApp(controller=ctrl, ytmusic=yt, storage=storage)
    async with app.run_test(size=(120, 38)) as pilot:
        # 1. Search for a song and press Enter -> auto-redirects to Queue view with theme-tinted playing row
        await pilot.press(*list("miku"))
        await pilot.press("enter")
        await pilot.pause(0.15)
        search_table = app.query_one("#search-table", TrackTable)
        assert app.focused is search_table

        await pilot.press("enter")
        await pilot.pause(0.15)
        q_table = app.query_one("#queue-table", TrackTable)
        assert app.query_one("#main-switcher").current == "view-queue"
        assert app.focused is q_table
        assert q_table._playing_rows == {0}
        assert q_table._playing_bg == THEMES["crimson"]["playing_bg"]
        assert q_table._playing_fg == THEMES["crimson"]["playing_fg"]

        # 2. Row style applies crimson playing colors, then updates to miku colors on theme switch
        row_style = q_table._get_row_style(0, Style())
        assert row_style.color is not None and row_style.color.name == THEMES["crimson"]["playing_fg"]
        assert row_style.bgcolor is not None and row_style.bgcolor.name == THEMES["crimson"]["playing_bg"]

        ctrl.set_theme("miku")
        app._apply_theme("miku")
        await pilot.pause(0.05)
        assert q_table._playing_bg == THEMES["miku"]["playing_bg"]
        assert q_table._playing_fg == THEMES["miku"]["playing_fg"]
        miku_style = q_table._get_row_style(0, Style())
        assert miku_style.color is not None and miku_style.color.name == THEMES["miku"]["playing_fg"]
        assert miku_style.bgcolor is not None and miku_style.bgcolor.name == THEMES["miku"]["playing_bg"]

        # 3. Backspace from Queue returns to Search and focuses search table
        await pilot.press("backspace")
        await pilot.pause(0.05)
        assert app.query_one("#main-switcher").current == "view-search"
        assert app.focused is search_table

        # 4. Multi-step history: Favorites (4) -> Search (1) -> Enter plays song -> Queue -> Backspace x2
        await pilot.press("4")
        await pilot.pause(0.05)
        assert app.query_one("#main-switcher").current == "view-favorites"
        await pilot.press("1")
        await pilot.pause(0.05)
        assert app.query_one("#main-switcher").current == "view-search"
        search_table.focus()
        await pilot.press("enter")
        await pilot.pause(0.15)
        assert app.query_one("#main-switcher").current == "view-queue"

        await pilot.press("backspace")
        await pilot.pause(0.05)
        assert app.query_one("#main-switcher").current == "view-search"
        await pilot.press("backspace")
        await pilot.pause(0.05)
        assert app.query_one("#main-switcher").current == "view-favorites"

        # 5. Backspace inside focused Search input deletes text and does NOT navigate back
        await pilot.press("ctrl+f")
        await pilot.pause(0.05)
        search_input = app.query_one("#search-input", Input)
        assert app.focused is search_input
        assert app.query_one("#main-switcher").current == "view-search"
        await pilot.press(*list("abc"))
        await pilot.pause(0.05)
        assert search_input.value == "abc"
        await pilot.press("backspace")
        await pilot.pause(0.05)
        assert search_input.value == "ab"
        assert app.query_one("#main-switcher").current == "view-search"
