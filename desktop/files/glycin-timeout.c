// SPDX-License-Identifier: GPL-3.0-or-later
#define _GNU_SOURCE
#include <dlfcn.h>
#include <glycin.h>
#include "startup.h"
#include "headroom.h"

#ifndef KAZENI_FILES_TIMEOUT_US
#define KAZENI_FILES_TIMEOUT_US (2 * G_TIME_SPAN_SECOND)
#endif
#ifndef KAZENI_FILES_COOLDOWN_US
#define KAZENI_FILES_COOLDOWN_US (5 * G_TIME_SPAN_SECOND)
#endif

typedef struct {
    GMutex mutex;
    GCond cond;
    gboolean finished;
    gint64 expires;
    GCancellable *cancellable;
} Deadline;

static GMutex cooldown_mutex;
static gint64 cooldown_until;

static gpointer
cancel_at_deadline(gpointer data)
{
    Deadline *deadline = data;

    g_mutex_lock(&deadline->mutex);
    while (!deadline->finished) {
        if (!g_cond_wait_until(&deadline->cond, &deadline->mutex, deadline->expires)) {
            if (deadline->finished)
                break;

            g_mutex_unlock(&deadline->mutex);

            g_mutex_lock(&cooldown_mutex);
            gint64 now = g_get_monotonic_time();
            if (now >= cooldown_until)
                cooldown_until = now + KAZENI_FILES_COOLDOWN_US;
            g_mutex_unlock(&cooldown_mutex);

            // Cancellation can invoke libglycin callbacks on this thread.
            Handshake pending = pending_handshake();
            g_cancellable_cancel(deadline->cancellable);
            finish_handshake(pending);
            return NULL;
        }
    }
    g_mutex_unlock(&deadline->mutex);
    return NULL;
}

static GThread *
start_deadline(Deadline *deadline, GCancellable *cancellable)
{
    if (!cancellable || g_cancellable_is_cancelled(cancellable))
        return NULL;

    g_mutex_init(&deadline->mutex);
    g_cond_init(&deadline->cond);
    deadline->cancellable = cancellable;
    deadline->expires = g_get_monotonic_time() + KAZENI_FILES_TIMEOUT_US;

    GThread *thread = g_thread_try_new("glycin-deadline", cancel_at_deadline, deadline, NULL);
    if (!thread) {
        g_cond_clear(&deadline->cond);
        g_mutex_clear(&deadline->mutex);
    }
    return thread;
}

static void
finish_deadline(Deadline *deadline, GThread *thread)
{
    if (!thread)
        return;

    g_mutex_lock(&deadline->mutex);
    deadline->finished = TRUE;
    g_cond_signal(&deadline->cond);
    g_mutex_unlock(&deadline->mutex);
    // Join before releasing the cancellable or the stack storage.
    g_thread_join(thread);
    g_cond_clear(&deadline->cond);
    g_mutex_clear(&deadline->mutex);
}

static GQuark
image_cancellable_key(void)
{
    return g_quark_from_static_string("kazeni-files-image-cancellable");
}

GlyImage *
gly_loader_load(GlyLoader *loader, GError **error)
{
    static GlyImage *(*real_load)(GlyLoader *, GError **);
    static gsize resolved;
    if (g_once_init_enter(&resolved)) {
        real_load = dlsym(RTLD_NEXT, "gly_loader_load");
        g_once_init_leave(&resolved, 1);
    }
    if (!real_load) {
        g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                            "Could not resolve gly_loader_load");
        return NULL;
    }

    g_mutex_lock(&cooldown_mutex);
    gboolean cooling_down = g_get_monotonic_time() < cooldown_until;
    g_mutex_unlock(&cooldown_mutex);
    if (cooling_down) {
        g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_TIMED_OUT,
                            "Image loading paused after a decoder timeout");
        return NULL;
    }

    if (low_decoder_budget("/proc/meminfo")) {
        g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_NO_SPACE,
                            "Not enough memory to start an image decoder");
        return NULL;
    }

    // libglycin 2.2.6 consumes the loader state in the synchronous call.
    GCancellable *cancellable = NULL;
    g_object_get(loader, "cancellable", &cancellable, NULL);

    Deadline deadline = {0};
    GThread *thread = start_deadline(&deadline, cancellable);
    GlyImage *image = real_load(loader, error);
    finish_deadline(&deadline, thread);

    if (image && cancellable)
        g_object_set_qdata_full(G_OBJECT(image), image_cancellable_key(),
                                g_steal_pointer(&cancellable), g_object_unref);
    g_clear_object(&cancellable);
    return image;
}

GlyFrame *
gly_image_get_specific_frame(GlyImage *image, GlyFrameRequest *request, GError **error)
{
    static GlyFrame *(*real_frame)(GlyImage *, GlyFrameRequest *, GError **);
    static gsize resolved;
    if (g_once_init_enter(&resolved)) {
        real_frame = dlsym(RTLD_NEXT, "gly_image_get_specific_frame");
        g_once_init_leave(&resolved, 1);
    }
    if (!real_frame) {
        g_set_error_literal(error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
                            "Could not resolve gly_image_get_specific_frame");
        return NULL;
    }

    GCancellable *cancellable = g_object_get_qdata(G_OBJECT(image), image_cancellable_key());
    Deadline deadline = {0};
    GThread *thread = start_deadline(&deadline, cancellable);
    GlyFrame *frame = real_frame(image, request, error);
    finish_deadline(&deadline, thread);
    return frame;
}
