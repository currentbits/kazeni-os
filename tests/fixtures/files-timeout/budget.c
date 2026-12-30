#include "headroom.h"

int
main(int argc, char **argv)
{
    g_assert_cmpint(argc, ==, 2);
    const char *path = argv[1];
    g_assert_false(low_decoder_budget(path));
    g_assert_true(g_file_set_contents(path, "MemAvailable:  270336 kB\n", -1, NULL));
    g_assert_false(low_decoder_budget(path));
    g_assert_true(g_file_set_contents(path, "MemAvailable:  270336 kB\nSwapFree: 0 kB\n", -1, NULL));
    g_assert_true(low_decoder_budget(path));
    g_assert_true(g_file_set_contents(path, "MemAvailable: 307199 kB\nSwapFree: 0 kB\n", -1, NULL));
    g_assert_true(low_decoder_budget(path));
    g_assert_true(g_file_set_contents(path, "SwapFree: 36864 kB\nMemAvailable: 270336 kB\n", -1, NULL));
    g_assert_false(low_decoder_budget(path));
    g_assert_true(g_file_set_contents(path, "MemAvailable: 353280 kB\nSwapFree: 0 kB\n", -1, NULL));
    g_assert_false(low_decoder_budget(path));
    return 0;
}
