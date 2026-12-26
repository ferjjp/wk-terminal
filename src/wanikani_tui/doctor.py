"""`wk doctor`: show what the terminal negotiates and draw a test kanji with each method."""

from __future__ import annotations

import os
import sys


def run() -> int:
    print(f"TERM={os.environ.get('TERM')}  TERM_PROGRAM={os.environ.get('TERM_PROGRAM')}  inside tmux: {bool(os.environ.get('TMUX'))}")
    print(f"stdout is a tty: {sys.__stdout__.isatty()}")
    from .platform import default_terminal_command, notification_backend, os_name
    from .audio import player

    print(f"os: {os_name()}   notifications: {notification_backend()}   audio player: {(player() or ['none'])[0]}")
    print(f"popup terminal: {default_terminal_command()}")
    from . import voice
    from .config import settings

    v_ok, v_why = voice.available(settings().voice_input)
    rec = voice.recorder_command(settings().voice_input)
    print(f"voice answers: {'ready' if v_ok else 'off'} (model {settings().voice_model}, recorder {rec[0] if rec else 'none'})"
          + ("" if v_ok else f"\n   {v_why}") + ("   try it: wk voice" if v_ok else ""))

    from textual_image import renderable
    from textual_image._terminal import get_cell_size
    from textual_image.renderable import sixel, tgp

    print(f"renderer negotiated with the terminal: {renderable.Image.__module__.rsplit('.', 1)[-1]}")
    from .widgets import ImageWidget

    print(f"renderer wk will actually use: {ImageWidget._Renderable.__module__.rsplit('.', 1)[-1] if ImageWidget else 'none'}")
    print(f"cell size (px): {get_cell_size()}")
    def safe(fn):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - no tty, or a terminal that doesn't answer
            return f"n/a ({type(exc).__name__})"

    print(f"kitty graphics query answered OK: {safe(tgp.query_terminal_support)}")
    print(f"sixel query answered OK: {safe(sixel.query_terminal_support)}")

    from rich.console import Console
    from textual_image.renderable.halfcell import Image as Half
    from textual_image.renderable.tgp import Image as TGP

    from .images import font_paths, text_image
    from .platform import cjk_font_install_hint

    fonts = font_paths()
    fp = fonts[0] if fonts else None
    print(f"CJK font for images: {fp or 'NOT FOUND'}")
    for extra in fonts[1:]:
        print(f"   fallback for missing glyphs: {extra}")
    if not fp:
        print(f"   kanji images will fall back to a tiny bitmap font; install one with:  {cjk_font_install_hint()}")
    print("   (your terminal also needs a Japanese-capable font for kana/kanji in text; ghostty and kitty fall back automatically)")
    img = text_image("水", "#ff00aa")
    console = Console()
    for name, cls in (("kitty graphics (tgp)", TGP), ("half cells", Half)):
        print(f"\n--- {name}: you should see a pink box with 水 below ---")
        try:
            console.print(cls(img, width=12, height=6))
        except Exception as exc:  # noqa: BLE001
            print(f"   failed: {exc}")
    print("\nIf only one of them is visible, start with:  wk --images tgp   or   wk --images halfcell")
    return 0
