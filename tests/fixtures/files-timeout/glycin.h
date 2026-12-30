#pragma once
#include <gio/gio.h>

typedef GObject GlyLoader;
GlyLoader *stub_loader_new(GCancellable *cancellable);
typedef GObject GlyImage;
typedef GObject GlyFrame;
typedef GObject GlyFrameRequest;

GlyImage *gly_loader_load(GlyLoader *loader, GError **error);
GlyFrame *gly_image_get_specific_frame(GlyImage *image, GlyFrameRequest *request, GError **error);
