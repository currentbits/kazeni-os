#include "glycin.h"
#include <string.h>

int
main(int argc, char **argv)
{
    g_assert_cmpint(argc, ==, 2);
    gboolean hang_load = strcmp(argv[1], "load") == 0;
    g_autoptr(GCancellable) token = g_cancellable_new();
    g_autoptr(GCancellable) other_token = g_cancellable_new();
    g_autoptr(GObject) loader = stub_loader_new(token);
    g_autoptr(GObject) other_loader = stub_loader_new(other_token);
    g_autoptr(GError) error = NULL;

    if (hang_load)
        g_object_set_data(G_OBJECT(loader), "hang", GINT_TO_POINTER(TRUE));
    g_autoptr(GObject) image = gly_loader_load(loader, &error);

    if (hang_load) {
        g_assert_null(image);
    } else {
        g_assert_no_error(error);
        g_assert_nonnull(image);
        g_assert_false(g_cancellable_is_cancelled(token));

        // The image must hold the token after both original owners release it.
        gpointer live_token = token;
        g_object_add_weak_pointer(G_OBJECT(token), &live_token);
        g_clear_object(&loader);
        g_clear_object(&token);
        g_assert_nonnull(live_token);

        g_autoptr(GObject) request = g_object_new(G_TYPE_OBJECT, NULL);
        g_autoptr(GObject) frame = gly_image_get_specific_frame(image, request, &error);
        g_assert_no_error(error);
        g_assert_nonnull(frame);
        g_assert_false(g_cancellable_is_cancelled(live_token));

        g_object_set_data(request, "error", GINT_TO_POINTER(TRUE));
        g_assert_null(gly_image_get_specific_frame(image, request, &error));
        g_assert_error(error, G_IO_ERROR, G_IO_ERROR_INVALID_DATA);
        g_assert_cmpstr(error->message, ==, "stub frame error");
        g_clear_error(&error);

        g_object_set_data(request, "hang", GINT_TO_POINTER(TRUE));
        g_assert_null(gly_image_get_specific_frame(image, request, &error));
        g_assert_true(g_cancellable_is_cancelled(live_token));
        g_clear_object(&image);
        g_assert_null(live_token);
    }
    g_assert_error(error, G_IO_ERROR, G_IO_ERROR_CANCELLED);
    g_clear_error(&error);

    g_assert_null(gly_loader_load(other_loader, &error));
    g_assert_error(error, G_IO_ERROR, G_IO_ERROR_TIMED_OUT);
    g_assert_null(g_object_get_data(G_OBJECT(other_loader), "called"));
    g_assert_false(g_cancellable_is_cancelled(other_token));
    g_clear_error(&error);

    g_usleep(G_TIME_SPAN_SECOND);
    g_autoptr(GObject) recovered = gly_loader_load(other_loader, &error);
    g_assert_no_error(error);
    g_assert_nonnull(recovered);
    g_assert_false(g_cancellable_is_cancelled(other_token));
    return 0;
}
