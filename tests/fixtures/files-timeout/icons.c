#include <gdk-pixbuf/gdk-pixbuf.h>

int
main(int argc, char **argv)
{
    g_assert_cmpint(argc, ==, 2);
    g_assert_cmpstr(g_getenv("LD_PRELOAD"), ==, g_getenv("PREVIOUS_PRELOAD"));
    g_assert_cmpstr(g_getenv("XDG_DATA_DIRS"), ==, "/usr/share:/opt/test/share");
    const char *const *dirs = g_get_system_data_dirs();
    g_assert_cmpstr(dirs[0], ==, "/usr/share/kazeni/files");
    g_assert_cmpstr(dirs[1], ==, "/usr/share");
    g_assert_cmpstr(dirs[2], ==, "/opt/test/share");
    g_autoptr(GFile) file = g_file_new_for_path(argv[1]);
    g_autoptr(GIcon) icon = g_file_icon_new(file);
    g_autoptr(GError) error = NULL;
    for (int scaled = 0; scaled <= 1; ++scaled) {
        g_autoptr(GInputStream) stream =
            g_loadable_icon_load(G_LOADABLE_ICON(icon), 24, NULL, NULL, &error);
        g_assert_no_error(error);
        g_autoptr(GdkPixbuf) pixels = scaled
            ? gdk_pixbuf_new_from_stream_at_scale(stream, 24, 24, TRUE, NULL, &error)
            : gdk_pixbuf_new_from_stream(stream, NULL, &error);
        if (g_str_has_suffix(argv[1], "/ordinary.png")) {
            g_assert_null(pixels);
            g_assert_nonnull(error);
            g_clear_error(&error);
        } else {
            g_assert_no_error(error);
            g_assert_nonnull(pixels);
            g_assert_cmpint(gdk_pixbuf_get_width(pixels), ==, 24);
            g_assert_cmpint(gdk_pixbuf_get_height(pixels), ==, 24);
            g_assert_cmpint(gdk_pixbuf_get_pixels(pixels)[3], ==, 255);
        }
    }
    return 0;
}
