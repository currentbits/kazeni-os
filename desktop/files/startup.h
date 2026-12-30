// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <glib.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/pidfd.h>
#include <sys/stat.h>
#include <unistd.h>

// In Glycin 2.2.6, cancelling during the initial D-Bus handshake can drop
// the connection future before it terminates the sandbox. At that point the
// decoder has no peer. Never signal by PID, executable name or timeout alone.
typedef struct {
    int process;
    int socket;
} Handshake;

static pid_t
only_child(const char *task)
{
    g_autofree char *path = g_build_filename(task, "children", NULL);
    g_autofree char *children = NULL;
    guint64 pid;
    if (!g_file_get_contents(path, &children, NULL, NULL) ||
        !g_ascii_string_to_unsigned(g_strstrip(children), 10, 1, G_MAXINT, &pid, NULL))
        return -1;
    return pid;
}

static pid_t
sandbox_child(pid_t pid)
{
    g_autofree char *task = g_strdup_printf("/proc/%d/task/%d", pid, pid);
    return only_child(task);
}

// The two bwrap supervisors close the loader socket. Only the decoder
// and Files still share that endpoint, and only until startup completes.
static int
shared_socket(pid_t decoder)
{
    g_autofree char *path = g_strdup_printf("/proc/%d/fd", decoder);
    g_autoptr(GDir) fds = g_dir_open(path, 0, NULL);
    if (!fds)
        return -1;
    const char *name;
    while ((name = g_dir_read_name(fds))) {
        guint64 number;
        struct stat remote, local;
        g_autofree char *link = g_build_filename(path, name, NULL);
        if (!g_ascii_string_to_unsigned(name, 10, 3, G_MAXINT, &number, NULL) ||
            stat(link, &remote) || !S_ISSOCK(remote.st_mode))
            continue;
        int fd = fcntl(number, F_DUPFD_CLOEXEC, 3);
        if (fd < 0)
            continue;
        struct pollfd check = { .fd = fd };
        if (!fstat(fd, &local) && local.st_dev == remote.st_dev &&
            local.st_ino == remote.st_ino && poll(&check, 1, 0) == 0)
            return fd;
        close(fd);
    }
    return -1;
}

static Handshake
pending_handshake(void)
{
    Handshake none = {-1, -1};
    g_autoptr(GDir) tasks = g_dir_open("/proc/self/task", 0, NULL);
    if (!tasks)
        return none;
    const char *name;
    while ((name = g_dir_read_name(tasks))) {
        g_autofree char *task = g_build_filename("/proc/self/task", name, NULL);
        g_autofree char *path = g_build_filename(task, "comm", NULL);
        g_autofree char *comm = NULL;
        if (!g_file_get_contents(path, &comm, NULL, NULL) || !g_str_equal(comm, "gly-hdl-loader\n"))
            continue;
        pid_t sandbox = only_child(task);
        if (sandbox < 0)
            continue;
        int process = pidfd_open(sandbox, 0);
        if (process < 0)
            continue;
        g_autofree char *exe = g_strdup_printf("/proc/%d/exe", sandbox);
        g_autofree char *target = g_file_read_link(exe, NULL);
        if (g_strcmp0(target, "/usr/bin/bwrap") == 0 && only_child(task) == sandbox) {
            pid_t init = sandbox_child(sandbox);
            pid_t decoder = init > 0 ? sandbox_child(init) : -1;
            int fd = decoder > 0 ? shared_socket(decoder) : -1;
            if (fd >= 0)
                return (Handshake){process, fd};
        }
        close(process);
    }
    return none;
}

static void
finish_handshake(Handshake pending)
{
    if (pending.process < 0)
        return;
    struct pollfd check = { .fd = pending.socket };
    if (poll(&check, 1, 250) == 1 && (check.revents & POLLHUP))
        pidfd_send_signal(pending.process, SIGKILL, NULL, 0);
    close(pending.socket);
    close(pending.process);
}
