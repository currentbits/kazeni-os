#include "glycin.h"
#include <poll.h>

typedef GObject StubLoader;
typedef GObjectClass StubLoaderClass;
G_DEFINE_TYPE(StubLoader, stub_loader, G_TYPE_OBJECT)

static void
stub_loader_get_property(GObject *object, guint id, GValue *value, GParamSpec *spec)
{
    if (id == 1) {
        g_assert_null(g_object_get_data(object, "called"));
        g_value_set_object(value, g_object_get_data(object, "token"));
    } else {
        G_OBJECT_WARN_INVALID_PROPERTY_ID(object, id, spec);
    }
}

static void
stub_loader_class_init(StubLoaderClass *klass)
{
    klass->get_property = stub_loader_get_property;
    g_object_class_install_property(
        klass, 1, g_param_spec_object("cancellable", NULL, NULL,
                                      G_TYPE_CANCELLABLE, G_PARAM_READABLE));
}

static void
stub_loader_init(StubLoader *loader)
{
    (void)loader;
}

GlyLoader *
stub_loader_new(GCancellable *cancellable)
{
    GlyLoader *loader = g_object_new(stub_loader_get_type(), NULL);
    g_object_set_data_full(loader, "token", g_object_ref(cancellable), g_object_unref);
    return loader;
}

static gboolean
wait_for_cancellation(GCancellable *cancellable, GError **error)
{
    GPollFD fd;
    g_assert_true(g_cancellable_make_pollfd(cancellable, &fd));
    struct pollfd poll_fd = { .fd = fd.fd, .events = POLLIN };
    g_assert_cmpint(poll(&poll_fd, 1, 5000), ==, 1);
    g_cancellable_release_fd(cancellable);
    return g_cancellable_set_error_if_cancelled(cancellable, error);
}

GlyImage *
gly_loader_load(GlyLoader *loader, GError **error)
{
    GCancellable *cancellable = g_object_get_data(loader, "token");

    g_object_set_data(G_OBJECT(loader), "called", GINT_TO_POINTER(TRUE));
    if (g_object_get_data(G_OBJECT(loader), "hang") &&
        wait_for_cancellation(cancellable, error))
        return NULL;

    GlyImage *image = g_object_new(G_TYPE_OBJECT, NULL);
    g_object_set_data(image, "stub-borrowed-cancellable", cancellable);
    return image;
}

GlyFrame *
gly_image_get_specific_frame(GlyImage *image, GlyFrameRequest *request, GError **error)
{
    if (g_object_get_data(request, "hang") &&
        wait_for_cancellation(g_object_get_data(image, "stub-borrowed-cancellable"), error))
        return NULL;

    if (g_object_get_data(request, "error")) {
        g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_INVALID_DATA, "stub frame error");
        return NULL;
    }

    return g_object_new(G_TYPE_OBJECT, NULL);
}
