// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <glib.h>
#include <stdio.h>

// Glycin 2.2.6 sets RLIMIT_AS to 80% of (MemAvailable + SwapFree - 200 MiB).
// At about 50 MiB of address space glycin-svg can abort during startup.
// Leave room for normal variation by requiring an estimated 80 MiB budget.
// A missing measurement leaves the normal sandbox and deadline in charge.
static gboolean
low_decoder_budget(const char *meminfo)
{
    FILE *input = fopen(meminfo, "re");
    if (!input)
        return FALSE;
    char line[256];
    guint64 available = 0, swap = 0;
    gboolean have_ram = FALSE, have_swap = FALSE;
    while (fgets(line, sizeof(line), input)) {
        if (sscanf(line, "MemAvailable: %" G_GUINT64_FORMAT, &available) == 1)
            have_ram = TRUE;
        if (sscanf(line, "SwapFree: %" G_GUINT64_FORMAT, &swap) == 1)
            have_swap = TRUE;
        if (have_ram && have_swap)
            break;
    }
    fclose(input);
    return have_ram && have_swap && available + swap < 300 * 1024;
}
