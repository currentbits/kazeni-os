#!/usr/bin/env python3
"""Exercise GTK 3 fallback icons on a disposable Kazeni desktop with default settings.

Only this process sees an empty glycin loader directory. An affected GTK 3
installation can abort when measuring the widget, just as Files did.
"""
import os
import tempfile

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk


def check():
    theme = Gtk.IconTheme.get_default()
    flags = Gtk.IconLookupFlags
    if not theme.has_icon("folder"):
        raise RuntimeError("The desktop icon theme does not provide folder icons")
    # Verify that this process really has no working decoder for Adwaita's folder icon.
    try:
        theme.load_icon("folder", 24, 0)
    except GLib.Error:
        pass
    else:
        raise RuntimeError("Normal image decoding is still available")
    for scale in (1, 2):
        for size in (16, 24, 48):
            for style in (flags.FORCE_REGULAR, flags.FORCE_SYMBOLIC):
                icon = theme.load_icon_for_scale("image-missing", size, scale,
                                                 style | flags.USE_BUILTIN | flags.GENERIC_FALLBACK)
                if (icon.get_width(), icon.get_height()) != (size * scale,) * 2:
                    raise RuntimeError(f"Wrong fallback dimensions for {size} at {scale}x")
    # This measurement reached g_assert_no_error in gtkiconhelper.c on the affected image.
    for name in ("folder", "go-next-symbolic", "kazeni-nonexistent-icon"):
        image = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON)
        image.show()
        minimum, _ = image.get_preferred_size()
        if min(minimum.width, minimum.height) <= 0:
            raise RuntimeError(f"GTK could not measure {name}")
    print("GTK 3 loaded fallback icons at 1x and 2x and measured the widgets without image loaders")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as empty:
        os.environ["GLYCIN_DATA_DIR"] = empty
        check()
