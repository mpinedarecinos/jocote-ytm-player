"""Click CLI subcommands and inline Rich Live mini-player for ytm-cli."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import click
from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ytm_cli import __version__
from ytm_cli.art import (
    THEME_ORDER,
    THEMES,
    get_theme,
    render_album_art,
    render_spectrum_bars,
    render_vinyl_fallback,
)
from ytm_cli.config import (
    VALID_THEMES,
    get_auth_path,
    get_config_dir,
    get_db_path,
    get_settings_path,
    load_settings,
    save_settings,
)
from ytm_cli.controller import PlayerController
from ytm_cli.models import PlaybackStatus, Track, format_duration
from ytm_cli.storage import LibraryStorage
from ytm_cli.stream import extract_video_id
from ytm_cli.tui.app import YTMApp
from ytm_cli.ytmusic import (
    YTMusicClient,
    import_auth_file,
    setup_browser_auth,
    verify_auth,
)

console = Console()


def _resolve_theme_accent(theme_name: str | None = None) -> tuple[str, str, dict[str, str]]:
    name = theme_name or load_settings().theme
    pal = get_theme(name)
    return pal["accent"], pal["accent2"], pal


def _poll_key_windows() -> str | None:
    import msvcrt

    if not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        code = msvcrt.getwch()
        return {"K": "LEFT", "M": "RIGHT", "H": "UP", "P": "DOWN"}.get(code, "")
    return ch


def _build_inline_player_card(
    controller: PlayerController,
    art_text: Text,
    dynamic_accent: str | None = None,
) -> Panel:
    pal = get_theme(controller.theme)
    primary = pal["accent"]
    secondary = pal["accent2"]
    track = controller.current_track
    status = controller.effective_status

    status_map = {
        PlaybackStatus.IDLE: ("[--] IDLE", "#8e8ea0"),
        PlaybackStatus.LOADING: ("[..] LOADING", "#ffbb33"),
        PlaybackStatus.BUFFERING: ("[..] BUFFERING", "#ffbb33"),
        PlaybackStatus.PLAYING: ("[>] PLAYING", primary),
        PlaybackStatus.PAUSED: ("[||] PAUSED", "#ffffff"),
        PlaybackStatus.ERROR: ("[!] ERROR", "#ff4455"),
    }
    badge_txt, badge_color = status_map.get(status, ("[--] IDLE", "#8e8ea0"))

    header_line = Text()
    header_line.append(f" {badge_txt} ", style=f"bold #0a0a0e on {badge_color}")
    if track:
        is_fav = controller.storage.is_favorite(track.video_id)
        if is_fav:
            header_line.append("  *", style=f"bold {primary}")
        header_line.append(f"  {track.title}", style="bold #ffffff")
    else:
        header_line.append("  No track loaded", style="#aaaaaa")

    artist_line = Text()
    if track:
        artist_line.append(track.artist_display, style="#c8c8d8")
        if track.album:
            artist_line.append(f"  -  {track.album}", style="#88889c")
        info = controller.current_stream_info
        if info and (info.ext or info.abr):
            parts = []
            if info.ext:
                parts.append(info.ext.upper())
            if info.abr:
                parts.append(f"{int(round(info.abr))} kbps")
            artist_line.append(f"   [{' | '.join(parts)}]", style=f"bold {secondary}")

    viz = render_spectrum_bars(
        controller.audio.spectrum[:12],
        primary_hex=primary,
        secondary_hex=secondary,
        height=3,
        active=(status == PlaybackStatus.PLAYING),
    )

    pos = controller.position
    dur = controller.duration
    bar_w = 34
    frac = max(0.0, min(1.0, pos / dur)) if dur > 0 else 0.0
    eighths = int(round(frac * bar_w * 8))
    full_blocks = eighths // 8
    partial_idx = eighths % 8
    has_partial = partial_idx > 0 and full_blocks < bar_w
    unfilled = max(0, bar_w - full_blocks - (1 if has_partial else 0))

    prog = Text()
    prog.append(f"{format_duration(pos)}  ", style=pal["accent_soft"])
    if full_blocks > 0:
        prog.append("█" * full_blocks, style=primary)
    if has_partial:
        prog.append(" ▏▎▍▌▋▊▉"[partial_idx], style=f"{primary} on #2a2a36")
    if unfilled > 0:
        prog.append("░" * unfilled, style="#3a3a4a")
    prog.append(f"  {format_duration(dur)}", style=pal["accent_soft"])

    vol = controller.audio.volume
    muted = controller.audio.muted
    segs = int(round(vol * 6))
    vol_bar = "=" * segs + "-" * (6 - segs)
    meta_line = Text()
    meta_line.append("VOL [", style="#8e8ea0")
    meta_line.append(vol_bar, style="#666677" if muted else primary)
    meta_line.append(f"] {int(round(vol * 100)):3d}%", style="#d0d0e0")
    if muted:
        meta_line.append(" [MUT]", style="bold #ff5566")
    if controller.shuffle:
        meta_line.append("  [SHF]", style=f"bold {primary}")
    if controller.repeat.value != "off":
        meta_line.append(f"  [RPT:{controller.repeat.value.upper()}]", style=f"bold {primary}")
    meta_line.append("  [RAD]" if controller.autoplay else "  [NO RAD]", style="#8e8ea0")
    meta_line.append(f"  |  {pal['name']}", style=f"{secondary}")

    up_next = Text()
    nxt_idx = controller.current_index + 1
    if 0 <= nxt_idx < len(controller.queue):
        nxt = controller.queue[nxt_idx]
        up_next.append("Up Next: ", style="#8e8ea0")
        up_next.append(f"{nxt.title} - {nxt.artist_display}", style="#bdbdd0")
    elif status == PlaybackStatus.ERROR and controller.error_message:
        up_next.append(f"Error: {controller.error_message[:70]}", style="#ff5566")

    right_col = Group(
        header_line,
        artist_line,
        Text(""),
        viz,
        Text(""),
        prog,
        meta_line,
        up_next,
    )

    grid = Table.grid(padding=(0, 2))
    grid.add_column(no_wrap=True)
    grid.add_column()
    grid.add_row(art_text, right_col)

    footer = (
        "[dim][Space] Pause  [<-/->] Seek  [n/p] Skip  [+/-] Vol  "
        "[m] Mute  [l] Fav  [t] Theme  [q] Quit[/dim]"
    )
    title_label = "[ 01 // MIKU ]" if controller.theme == "miku" else "[ YTM // HI-FI ]"
    return Panel(
        grid,
        title=f"[bold {primary}]{title_label}[/bold {primary}]",
        subtitle=footer,
        border_style=primary,
        box=box.ASCII,
        padding=(1, 2),
    )


def _run_inline_player(controller: PlayerController, track: Track, no_radio: bool) -> None:
    controller.autoplay = not no_radio
    controller.play_track(track, replace_queue=True, seed_radio=not no_radio)

    art_lock = threading.RLock()
    state: dict[str, Any] = {
        "vid": None,
        "art": render_vinyl_fallback(26, 13, get_theme(controller.theme)["accent"]),
        "accent": None,
    }

    def _maybe_refresh_art() -> None:
        cur = controller.current_track
        vid = cur.video_id if cur else None
        if not cur or vid == state["vid"]:
            return
        state["vid"] = vid

        def _fetch() -> None:
            pal = get_theme(controller.theme)
            rendered, dom = render_album_art(
                cur.thumbnail_url, width=26, height=13, fallback_accent=pal["accent"]
            )
            with art_lock:
                if controller.current_track and controller.current_track.video_id == vid:
                    state["art"] = rendered
                    state["accent"] = dom

        threading.Thread(target=_fetch, daemon=True, name="ytm-cli-art").start()

    posix_old_settings = None
    posix_fd = None
    if os.name != "nt" and sys.stdin.isatty():
        import termios
        import tty

        posix_fd = sys.stdin.fileno()
        posix_old_settings = termios.tcgetattr(posix_fd)
        tty.setcbreak(posix_fd)

    def _poll_key() -> str | None:
        if os.name == "nt":
            return _poll_key_windows()
        if posix_fd is None:
            return None
        import select

        rlist, _, _ = select.select([sys.stdin], [], [], 0.0)
        if not rlist:
            return None
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            r2, _, _ = select.select([sys.stdin], [], [], 0.02)
            if r2:
                seq = sys.stdin.read(2)
                if seq == "[D":
                    return "LEFT"
                if seq == "[C":
                    return "RIGHT"
            return ""
        return ch

    try:
        with Live(
            _build_inline_player_card(controller, state["art"], state["accent"]),
            console=console,
            refresh_per_second=10,
            transient=False,
        ) as live:
            while True:
                _maybe_refresh_art()
                with art_lock:
                    art_snapshot = state["art"]
                    accent_snapshot = state["accent"]
                live.update(
                    _build_inline_player_card(controller, art_snapshot, accent_snapshot)
                )

                key = _poll_key()
                if key is not None:
                    if key in ("q", "Q", "\x03"):
                        break
                    if key == " ":
                        controller.toggle_pause()
                    elif key in ("n", "N"):
                        controller.next_track()
                    elif key in ("p", "P"):
                        controller.prev_track()
                    elif key == "LEFT":
                        controller.seek_relative(-5.0)
                    elif key == "RIGHT":
                        controller.seek_relative(5.0)
                    elif key in ("+", "="):
                        controller.adjust_volume(0.05)
                    elif key in ("-", "_"):
                        controller.adjust_volume(-0.05)
                    elif key in ("m", "M"):
                        controller.toggle_mute()
                    elif key in ("l", "L"):
                        cur = controller.current_track
                        if cur:
                            controller.storage.toggle_favorite(cur)
                    elif key in ("t", "T"):
                        controller.cycle_theme()

                if (
                    controller.status == PlaybackStatus.IDLE
                    and controller.current_index >= 0
                    and not controller.autoplay
                    and not controller.audio.is_active
                ):
                    break

                time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        if posix_old_settings is not None and posix_fd is not None:
            import termios

            termios.tcsetattr(posix_fd, termios.TCSADRAIN, posix_old_settings)
        controller.shutdown()


@click.group(invoke_without_command=True)
@click.version_option(version=__version__, prog_name="ytm")
@click.pass_context
def main(ctx: click.Context) -> None:
    """YouTube Music CLI & Studio TUI Player."""
    if ctx.invoked_subcommand is None:
        YTMApp().run()


@main.command()
@click.option("--query", "-q", default=None, help="Run an initial search on startup.")
@click.option(
    "--theme",
    type=click.Choice(THEME_ORDER, case_sensitive=False),
    default=None,
    help="Override active studio theme.",
)
def tui(query: str | None, theme: str | None) -> None:
    """Launch the full-screen interactive YouTube Music TUI."""
    controller = PlayerController()
    if theme:
        controller.set_theme(theme.lower())
    YTMApp(controller=controller, initial_query=query).run()


@main.command()
@click.argument("query")
@click.option("--tui", "use_tui", is_flag=True, help="Launch in full-screen TUI mode.")
@click.option("--no-radio", is_flag=True, help="Disable automatic YouTube Music radio queue.")
@click.option(
    "--theme",
    type=click.Choice(THEME_ORDER, case_sensitive=False),
    default=None,
    help="Override active studio theme.",
)
def play(query: str, use_tui: bool, no_radio: bool, theme: str | None) -> None:
    """Search and play a song, URL, or video ID directly from the terminal."""
    yt = YTMusicClient()
    vid = extract_video_id(query)
    if vid:
        track = yt.get_track_by_id(vid)
    else:
        console.print(f"[dim]Searching YouTube Music for '{query}'...[/dim]")
        songs = yt.search_songs(query, limit=1)
        if not songs:
            console.print(f"[bold red]No tracks found for:[/bold red] {query}")
            raise SystemExit(1)
        track = songs[0]

    controller = PlayerController(ytmusic=yt)
    if theme:
        controller.set_theme(theme.lower())
    if no_radio:
        controller.autoplay = False

    if use_tui:
        YTMApp(controller=controller, initial_track=track).run()
    else:
        _run_inline_player(controller, track, no_radio=no_radio)


@main.command()
@click.argument("query", required=False, default=None)
@click.option(
    "--type",
    "search_type",
    type=click.Choice(["songs", "albums", "playlists", "artists"], case_sensitive=False),
    default="songs",
    show_default=True,
    help="Result category to search.",
)
@click.option("--limit", default=10, show_default=True, help="Maximum results to display.")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON.")
@click.option(
    "--tui",
    "-i",
    "use_tui",
    is_flag=True,
    help="Open directly in the full-screen TUI search view.",
)
@click.option(
    "--theme",
    type=click.Choice(THEME_ORDER, case_sensitive=False),
    default=None,
    help="Override active studio theme (TUI mode).",
)
def search(
    query: str | None,
    search_type: str,
    limit: int,
    as_json: bool,
    use_tui: bool,
    theme: str | None,
) -> None:
    """Search YouTube Music, or open directly into the TUI search view."""
    kind = search_type.lower()
    if use_tui or not query:
        controller = PlayerController()
        if theme:
            controller.set_theme(theme.lower())
        YTMApp(controller=controller, initial_query=query, initial_filter=kind).run()
        return

    yt = YTMusicClient()
    primary, _, _ = _resolve_theme_accent()

    if kind == "songs":
        items = yt.search_songs(query, limit=limit)
        if as_json:
            click.echo(
                json.dumps(
                    [
                        {
                            "video_id": t.video_id,
                            "title": t.title,
                            "artists": t.artists,
                            "album": t.album,
                            "duration_seconds": t.duration_seconds,
                        }
                        for t in items
                    ],
                    indent=2,
                )
            )
            return
        table = Table(
            title=f"Songs matching '{query}'",
            box=box.ASCII,
            border_style=primary,
            header_style=f"bold {primary}",
        )
        table.add_column("#", style="dim", width=4)
        table.add_column("Title", style="bold #ffffff")
        table.add_column("Artist")
        table.add_column("Album")
        table.add_column("Duration", justify="right")
        table.add_column("Video ID", style="dim")
        for i, t in enumerate(items, 1):
            table.add_row(str(i), t.title, t.artist_display, t.album or "", t.duration_display, t.video_id)
        console.print(table)
    elif kind == "albums":
        items_a = yt.search_albums(query, limit=limit)
        if as_json:
            click.echo(
                json.dumps(
                    [
                        {
                            "browse_id": a.browse_id,
                            "title": a.title,
                            "artists": a.artists,
                            "year": a.year,
                        }
                        for a in items_a
                    ],
                    indent=2,
                )
            )
            return
        table = Table(
            title=f"Albums matching '{query}'",
            box=box.ASCII,
            border_style=primary,
            header_style=f"bold {primary}",
        )
        table.add_column("#", style="dim", width=4)
        table.add_column("Album", style="bold #ffffff")
        table.add_column("Artist")
        table.add_column("Year")
        table.add_column("Browse ID", style="dim")
        for i, a in enumerate(items_a, 1):
            table.add_row(str(i), a.title, a.artist_display, a.year or "", a.browse_id)
        console.print(table)
    elif kind == "playlists":
        items_p = yt.search_playlists(query, limit=limit)
        if as_json:
            click.echo(
                json.dumps(
                    [
                        {
                            "playlist_id": p.playlist_id,
                            "title": p.title,
                            "author": p.author,
                            "track_count": p.track_count,
                        }
                        for p in items_p
                    ],
                    indent=2,
                )
            )
            return
        table = Table(
            title=f"Playlists matching '{query}'",
            box=box.ASCII,
            border_style=primary,
            header_style=f"bold {primary}",
        )
        table.add_column("#", style="dim", width=4)
        table.add_column("Playlist", style="bold #ffffff")
        table.add_column("Author")
        table.add_column("Tracks", justify="right")
        table.add_column("Playlist ID", style="dim")
        for i, p in enumerate(items_p, 1):
            cnt = str(p.track_count) if p.track_count is not None else "?"
            table.add_row(str(i), p.title, p.author or "", cnt, p.playlist_id)
        console.print(table)
    else:
        items_r = yt.search_artists(query, limit=limit)
        if as_json:
            click.echo(
                json.dumps(
                    [
                        {
                            "browse_id": r.browse_id,
                            "name": r.name,
                            "subscribers": r.subscribers,
                        }
                        for r in items_r
                    ],
                    indent=2,
                )
            )
            return
        table = Table(
            title=f"Artists matching '{query}'",
            box=box.ASCII,
            border_style=primary,
            header_style=f"bold {primary}",
        )
        table.add_column("#", style="dim", width=4)
        table.add_column("Artist", style="bold #ffffff")
        table.add_column("Subscribers")
        table.add_column("Browse ID", style="dim")
        for i, r in enumerate(items_r, 1):
            table.add_row(str(i), r.name, r.subscribers or "", r.browse_id)
        console.print(table)


@main.command()
@click.argument("name", required=False, default=None)
def theme(name: str | None) -> None:
    """List curated studio themes or switch the active theme."""
    settings = load_settings()
    if name is not None:
        key = name.strip().lower()
        if key not in VALID_THEMES:
            console.print(
                f"[bold red]Unknown theme '{name}'.[/bold red] Valid themes: {', '.join(THEME_ORDER)}"
            )
            raise SystemExit(1)
        settings.theme = key
        save_settings(settings)
        pal = get_theme(key)
        console.print(f"[bold {pal['accent']}][OK] Active theme set to {pal['name']}[/bold {pal['accent']}]")
        return

    pal_active = get_theme(settings.theme)
    table = Table(
        title="Studio Themes",
        box=box.ASCII,
        border_style=pal_active["accent"],
        header_style=f"bold {pal_active['accent']}",
    )
    table.add_column("Key")
    table.add_column("Swatch")
    table.add_column("Name", style="bold #ffffff")
    table.add_column("Style")
    table.add_column("Active", justify="center")
    for key in THEME_ORDER:
        pal = THEMES[key]
        swatch = Text()
        swatch.append("####", style=f"bold {pal['accent']}")
        swatch.append(" ")
        swatch.append("####", style=f"bold {pal['accent2']}")
        active_mark = f"[bold {pal['accent']}][*][/bold {pal['accent']}]" if key == settings.theme else ""
        table.add_row(key, swatch, pal["name"], pal["tagline"], active_mark)
    console.print(table)


@main.group()
def auth() -> None:
    """Manage optional YouTube Music account authentication."""


@auth.command("login")
@click.option("--file", "src_file", type=click.Path(exists=True, path_type=Path), default=None, help="Import an existing ytmusicapi JSON file.")
def auth_login(src_file: Path | None) -> None:
    """Connect your YouTube Music account via browser request headers or JSON file."""
    target = get_auth_path()
    if src_file is not None:
        import_auth_file(src_file, target)
    else:
        console.print(
            Panel(
                "1. Open [bold]https://music.youtube.com[/bold] signed in.\n"
                "2. Open DevTools -> Network -> filter for [bold]/browse[/bold].\n"
                "3. Copy the [bold]Request Headers[/bold] from any authenticated POST request.\n"
                "4. Paste them below, then enter an empty line (or Ctrl+Z / Ctrl+D) to finish.",
                title="YouTube Music Browser Auth",
                box=box.ASCII,
                border_style="cyan",
            )
        )
        lines: list[str] = []
        while True:
            try:
                line = input()
            except EOFError:
                break
            if not line.strip() and lines:
                break
            lines.append(line)
        headers_raw = "\n".join(lines).strip()
        if not headers_raw:
            console.print("[bold red]No headers provided. Cancelled.[/bold red]")
            raise SystemExit(1)
        setup_browser_auth(headers_raw, target)

    ok, msg = verify_auth(target)
    if ok:
        console.print(f"[bold green][OK] {msg}[/bold green]")
    else:
        console.print(f"[bold yellow][!] Saved to {target}, but check failed:[/bold yellow] {msg}")


@auth.command("status")
def auth_status() -> None:
    """Show current YouTube Music authentication state."""
    path = get_auth_path()
    primary, _, _ = _resolve_theme_accent()
    if not path.exists():
        console.print(
            Panel(
                f"Mode: [bold]Anonymous (Guest)[/bold]\nAuth file: [dim]{path}[/dim] (not configured)\n"
                "Run [bold]ytm auth login[/bold] to sync liked songs & cloud playlists.",
                title="Auth Status",
                box=box.ASCII,
                border_style=primary,
            )
        )
        return
    ok, msg = verify_auth(path)
    status_str = f"[bold green]Authenticated[/bold green] - {msg}" if ok else f"[bold red]Invalid/Expired[/bold red] - {msg}"
    console.print(
        Panel(
            f"Status: {status_str}\nAuth file: [dim]{path}[/dim]",
            title="Auth Status",
            box=box.ASCII,
            border_style=primary,
        )
    )


@auth.command("logout")
def auth_logout() -> None:
    """Delete stored YouTube Music credentials."""
    path = get_auth_path()
    if path.exists():
        path.unlink()
        console.print("[green][OK] Removed stored YouTube Music credentials.[/green]")
    else:
        console.print("[dim]No stored credentials found.[/dim]")


@main.group(invoke_without_command=True)
@click.pass_context
def playlists(ctx: click.Context) -> None:
    """Manage local (and view linked YouTube Music) playlists."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(playlists_list)


@playlists.command("list")
def playlists_list() -> None:
    """List local and linked YouTube Music playlists."""
    storage = LibraryStorage()
    yt = YTMusicClient()
    items = storage.list_playlists()
    if yt.is_authenticated:
        items.extend(yt.get_library_playlists(limit=50))
    primary, _, _ = _resolve_theme_accent()
    if not items:
        console.print("[dim]No playlists yet. Create one with `ytm playlists create <name>`.[/dim]")
        return
    table = Table(
        title="Playlists",
        box=box.ASCII,
        border_style=primary,
        header_style=f"bold {primary}",
    )
    table.add_column("Name", style="bold #ffffff")
    table.add_column("Source")
    table.add_column("Tracks", justify="right")
    for pl in items:
        src = "Local" if pl.is_local else (pl.author or "YouTube Music")
        cnt = str(pl.track_count) if pl.track_count is not None else "?"
        table.add_row(pl.title, src, cnt)
    console.print(table)


@playlists.command("create")
@click.argument("name")
def playlists_create(name: str) -> None:
    """Create a new local playlist."""
    storage = LibraryStorage()
    storage.create_playlist(name)
    console.print(f"[green][OK] Created local playlist '{name}'.[/green]")


@playlists.command("show")
@click.argument("name")
def playlists_show(name: str) -> None:
    """Show tracks inside a local playlist."""
    storage = LibraryStorage()
    tracks = storage.get_playlist_tracks(name)
    primary, _, _ = _resolve_theme_accent()
    if not tracks:
        console.print(f"[dim]No tracks in local playlist '{name}'.[/dim]")
        return
    table = Table(
        title=f"Playlist: {name}",
        box=box.ASCII,
        border_style=primary,
        header_style=f"bold {primary}",
    )
    table.add_column("#", style="dim", width=4)
    table.add_column("Title", style="bold #ffffff")
    table.add_column("Artist")
    table.add_column("Duration", justify="right")
    for i, t in enumerate(tracks, 1):
        table.add_row(str(i), t.title, t.artist_display, t.duration_display)
    console.print(table)


@playlists.command("delete")
@click.argument("name")
def playlists_delete(name: str) -> None:
    """Delete a local playlist."""
    storage = LibraryStorage()
    deleted = storage.delete_playlist(name)
    if deleted:
        console.print(f"[green][OK] Deleted local playlist '{name}'.[/green]")
    else:
        console.print(f"[yellow]Playlist '{name}' not found.[/yellow]")


@main.command()
@click.option("--limit", default=20, show_default=True, help="Number of recent tracks to show.")
def history(limit: int) -> None:
    """Show recently played tracks."""
    storage = LibraryStorage()
    items = storage.get_history(limit=limit)
    primary, _, _ = _resolve_theme_accent()
    if not items:
        console.print("[dim]No playback history yet.[/dim]")
        return
    table = Table(
        title="Listening History",
        box=box.ASCII,
        border_style=primary,
        header_style=f"bold {primary}",
    )
    table.add_column("Played", style="dim")
    table.add_column("Title", style="bold #ffffff")
    table.add_column("Artist")
    table.add_column("Duration", justify="right")
    for track, ts in items:
        when = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        table.add_row(when, track.title, track.artist_display, track.duration_display)
    console.print(table)


@main.command()
def doctor() -> None:
    """Run environment and audio diagnostics."""
    primary, _, pal = _resolve_theme_accent()
    table = Table(
        title="ytm-cli Environment Diagnostics",
        box=box.ASCII,
        border_style=primary,
        header_style=f"bold {primary}",
    )
    table.add_column("Check", style="bold #ffffff")
    table.add_column("Status")
    table.add_column("Details", style="dim")

    table.add_row("Python", "[green][OK][/green]", sys.version.split()[0])

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        try:
            out = subprocess.check_output([ffmpeg_bin, "-version"], text=True, stderr=subprocess.STDOUT)
            first_line = out.splitlines()[0] if out else "installed"
        except Exception:  # noqa: BLE001
            first_line = "installed"
        table.add_row("ffmpeg", "[green][OK][/green]", f"{ffmpeg_bin} ({first_line[:48]})")
    else:
        table.add_row("ffmpeg", "[red][MISSING][/red]", "Install ffmpeg and add it to PATH")

    try:
        import yt_dlp.version as ydl_ver

        table.add_row("yt-dlp", "[green][OK][/green]", getattr(ydl_ver, "__version__", "installed"))
    except Exception as exc:  # noqa: BLE001
        table.add_row("yt-dlp", "[red][ERROR][/red]", str(exc))

    try:
        import ytmusicapi

        table.add_row("ytmusicapi", "[green][OK][/green]", getattr(ytmusicapi, "__version__", "installed"))
    except Exception as exc:  # noqa: BLE001
        table.add_row("ytmusicapi", "[red][ERROR][/red]", str(exc))

    try:
        import PIL

        table.add_row("Pillow", "[green][OK][/green]", getattr(PIL, "__version__", "installed"))
    except Exception as exc:  # noqa: BLE001
        table.add_row("Pillow", "[red][ERROR][/red]", str(exc))

    try:
        import sounddevice as sd

        dev = sd.query_devices(kind="output")
        dev_name = dev.get("name", "Default Output") if isinstance(dev, dict) else str(dev)
        table.add_row("Audio Output", "[green][OK][/green]", str(dev_name))
    except Exception as exc:  # noqa: BLE001
        table.add_row("Audio Output", "[yellow][WARN][/yellow]", str(exc))

    table.add_row("Audio Isolation", "[green][OK][/green]", "Dedicated worker process (ytm_cli._audio_worker)")
    table.add_row("Studio Theme", "[green][OK][/green]", f"{pal['name']} ({load_settings().theme})")
    table.add_row("Config Dir", "[green][OK][/green]", str(get_config_dir()))
    table.add_row("Database", "[green][OK][/green]", str(get_db_path()))
    table.add_row("Settings", "[green][OK][/green]", str(get_settings_path()))
    auth_path = get_auth_path()
    table.add_row(
        "YouTube Music Auth",
        "[green][LINKED][/green]" if auth_path.exists() else "[cyan][GUEST][/cyan]",
        str(auth_path) if auth_path.exists() else "Anonymous mode (run `ytm auth login` to link)",
    )

    console.print(table)
