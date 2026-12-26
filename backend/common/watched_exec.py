"""Run a command whose process group cannot outlive the process that started it (see process_group.owned_process).

    python -I -S watched_exec.py <socket descriptor> <grace seconds> <command> [args...]

The command replaces this process, so its pid, group and exit status are the command's own. A forked watcher stays in
the group and waits on the socket. A byte means that the command has ended. End of file means that the starter died,
even by SIGKILL. The watcher signals its own group, so a reused process number can never be hit.
"""

import os
import signal
import sys
import time


def watch(channel, grace):
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, signal.SIG_IGN)
    # A reader of the command's output waits until every copy is closed.
    null = os.open(os.devnull, os.O_RDWR)
    for stream in range(3):
        os.dup2(null, stream)
    try:
        finished = os.read(channel, 1)
    except ConnectionResetError:
        finished = b""
    if not finished:
        os.killpg(0, signal.SIGTERM)
        time.sleep(grace)
    os.killpg(0, signal.SIGKILL)


def main():
    channel, grace, command = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3:]
    if os.fork() == 0:
        watch(channel, grace)
    # Python ignores these signals, and ignored signals stay ignored in the command.
    for signum in (signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(signum, signal.SIG_DFL)
    try:
        os.execvp(command[0], command)
    except OSError as error:
        os.write(channel, str(error.errno).encode())
        os._exit(127)


if __name__ == "__main__":
    main()
