#define _GNU_SOURCE
#include "startup.h"
#include <sys/socket.h>
#include <sys/wait.h>

static void
check_disconnect(gboolean disconnect)
{
    int pair[2], ready[2];
    g_assert_cmpint(socketpair(AF_UNIX, SOCK_STREAM, 0, pair), ==, 0);
    g_assert_cmpint(pipe(ready), ==, 0);
    pid_t child = fork();
    g_assert_cmpint(child, >=, 0);
    if (!child) {
        close(pair[0]);
        close(ready[0]);
        // A service runner may block or ignore SIGTERM across exec. The
        // control must be able to receive it before advertising readiness.
        sigset_t termination;
        sigemptyset(&termination);
        sigaddset(&termination, SIGTERM);
        if (signal(SIGTERM, SIG_DFL) == SIG_ERR ||
            sigprocmask(SIG_UNBLOCK, &termination, NULL) != 0)
            _exit(3);
        if (write(ready[1], "x", 1) != 1)
            _exit(1);
        sleep(3);
        _exit(2);
    }
    close(ready[1]);
    char byte;
    g_assert_cmpint(read(ready[0], &byte, 1), ==, 1);
    close(ready[0]);
    Handshake pending = {pidfd_open(child, 0), shared_socket(child)};
    g_assert_cmpint(pending.process, >=, 0);
    g_assert_cmpint(pending.socket, >=, 0);
    // This is an ordinary test child, never a Glycin sandbox.
    g_assert_cmpint(pending_handshake().process, ==, -1);
    close(pair[1]);
    if (disconnect)
        close(pair[0]);
    finish_handshake(pending);
    int status;
    if (!disconnect) {
        close(pair[0]);
        g_assert_cmpint(kill(child, SIGTERM), ==, 0);
    }
    g_assert_cmpint(waitpid(child, &status, 0), ==, child);
    g_assert_true(WIFSIGNALED(status));
    g_assert_cmpint(WTERMSIG(status), ==, disconnect ? SIGKILL : SIGTERM);
}

int
main(void)
{
    check_disconnect(FALSE);
    check_disconnect(TRUE);
    return 0;
}
