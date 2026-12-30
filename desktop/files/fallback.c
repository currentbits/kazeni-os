// SPDX-License-Identifier: GPL-3.0-or-later
#define _GNU_SOURCE
#include <dlfcn.h>
#include <gdk-pixbuf/gdk-pixbuf.h>
#include <string.h>

#ifndef LIBRARY
#define LIBRARY "/usr/lib/kazeni/libkazeni-files.so"
#endif

__attribute__((constructor))
static void
configure_files(void)
{
    const char *value = g_getenv("LD_PRELOAD");
    if (g_strcmp0(value, LIBRARY) == 0)
        g_unsetenv("LD_PRELOAD");
    else if (value && g_str_has_prefix(value, LIBRARY ":"))
        g_setenv("LD_PRELOAD", value + sizeof(LIBRARY), TRUE);

    // Cache one extra GLib data directory for this process only. Glycin
    // checks user overrides first, then the first matching system loader.
    g_autofree char *previous = g_strdup(g_getenv("XDG_DATA_DIRS"));
    const char *system = previous && *previous ? previous : "/usr/local/share:/usr/share";
    g_autofree char *dirs = g_strconcat("/usr/share/kazeni/files:", system, NULL);
    g_setenv("XDG_DATA_DIRS", dirs, TRUE);
    g_get_system_data_dirs();
    if (previous)
        g_setenv("XDG_DATA_DIRS", previous, TRUE);
    else
        g_unsetenv("XDG_DATA_DIRS");
}

// GTK 3 asserts if image-missing itself fails. The Kazeni icon cache already
// contains its pixels. Other themes can send it through the stalled decoder.
// Tag just that icon's stream, never an ordinary file or thumbnail.
static const char fallback_key[] = "kazeni-files-missing-icon";

GInputStream *
g_loadable_icon_load(GLoadableIcon *icon, int size, char **type,
                     GCancellable *cancellable, GError **error)
{
    static __typeof__(&g_loadable_icon_load) load;
    static gsize resolved;
    if (g_once_init_enter(&resolved)) {
        load = dlsym(RTLD_NEXT, "g_loadable_icon_load");
        g_once_init_leave(&resolved, 1);
    }
    g_return_val_if_fail(load, NULL);
    GInputStream *stream = load(icon, size, type, cancellable, error);
    if (stream && G_IS_FILE_ICON(icon)) {
        g_autofree char *name = g_file_get_basename(g_file_icon_get_file(G_FILE_ICON(icon)));
        if (name && (g_str_has_prefix(name, "image-missing.") ||
                     g_str_has_prefix(name, "image-missing-symbolic.")))
            g_object_set_data(G_OBJECT(stream), fallback_key, GINT_TO_POINTER(CLAMP(size, 8, 512)));
    }
    return stream;
}

static GdkPixbuf *
placeholder(GInputStream *stream, GdkPixbuf *pixbuf, GError **error)
{
    if (pixbuf)
        return pixbuf;
    int size = GPOINTER_TO_INT(g_object_get_data(G_OBJECT(stream), fallback_key));
    if (!size)
        return NULL;

    // Draw a cross directly. A second attempt to decode an image can fail too.
    pixbuf = gdk_pixbuf_new(GDK_COLORSPACE_RGB, TRUE, 8, size, size);
    if (!pixbuf)
        return NULL;
    g_clear_error(error);
    gdk_pixbuf_fill(pixbuf, 0);
    int stride = gdk_pixbuf_get_rowstride(pixbuf);
    for (int y = 0; y < size; ++y) {
        guchar *row = gdk_pixbuf_get_pixels(pixbuf) + y * stride;
        for (int x = 0; x < size; ++x)
            if (ABS(x - y) <= size / 24 || ABS(x + y + 1 - size) <= size / 24)
                memcpy(row + 4 * x, "\x90\x90\x90\xff", 4);
    }
    return pixbuf;
}

GdkPixbuf *
gdk_pixbuf_new_from_stream(GInputStream *stream, GCancellable *cancel, GError **error)
{
    static __typeof__(&gdk_pixbuf_new_from_stream) read_icon;
    static gsize resolved;
    if (g_once_init_enter(&resolved)) {
        read_icon = dlsym(RTLD_NEXT, "gdk_pixbuf_new_from_stream");
        g_once_init_leave(&resolved, 1);
    }
    g_return_val_if_fail(read_icon, NULL);
    return placeholder(stream, read_icon(stream, cancel, error), error);
}

GdkPixbuf *
gdk_pixbuf_new_from_stream_at_scale(GInputStream *stream, int width, int height,
                                    gboolean preserve, GCancellable *cancel, GError **error)
{
    static __typeof__(&gdk_pixbuf_new_from_stream_at_scale) scale;
    static gsize resolved;
    if (g_once_init_enter(&resolved)) {
        scale = dlsym(RTLD_NEXT, "gdk_pixbuf_new_from_stream_at_scale");
        g_once_init_leave(&resolved, 1);
    }
    g_return_val_if_fail(scale, NULL);
    return placeholder(stream, scale(stream, width, height, preserve, cancel, error), error);
}
