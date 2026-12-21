"""Fake ssh for tests: parses options like ssh does, then runs the remote command locally, the way sshd runs it."""
import json
import os
import subprocess
import sys
import threading
import time

args = sys.argv[1:]
SKIP = {"-T", "-t", "-tt", "-x", "-N", "-q", "-v"}
WITH_VALUE = {"-o", "-p", "-i", "-l", "-F", "-J", "-S", "-O"}
i = 0
while i < len(args):
    a = args[i]
    if a == "--":
        i += 1
        break
    if a in SKIP:
        i += 1
        continue
    if a in WITH_VALUE:
        i += 2
        continue
    if a.startswith("-o") and len(a) > 2:
        i += 1
        continue
    sys.stderr.write(f"fake ssh: unexpected argument {a}\n")
    sys.exit(255)
if i >= len(args):
    sys.stderr.write("ssh: missing host\n")
    sys.exit(255)
host = args[i]
command = " ".join(args[i + 1:])
if host == "unreachable":
    sys.stderr.write("ssh: connect to host unreachable port 22: Connection refused\n")
    sys.exit(255)
if host == "unreachable-slow":                     # an unreachable host that does not answer for a while
    time.sleep(12)
    sys.stderr.write("ssh: connect to host unreachable port 22: Connection refused\n")
    sys.exit(255)
delay = float(os.environ.get("FAKE_SSH_DELAY") or 0)
if delay > 0:                                      # the network is slow: nothing reads stdin for a while
    time.sleep(delay)
hold = float(os.environ.get("FAKE_SSH_HOLD") or 0)
if hold > 0 and command == "sh -s":
    # like a ControlMaster master with a background job holding the channel: this client exits, a helper keeps
    # its stdout/stderr open that much longer (only for the streaming runner; fixed scripts close cleanly)
    subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({hold})"],
                     stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr, start_new_session=True)
noise = os.environ.get("FAKE_SSH_NOISE")
repeat = int(os.environ.get("FAKE_SSH_NOISE_REPEAT") or 1)   # more noise than one env var can hold
exit_code = os.environ.get("FAKE_SSH_EXIT")
if exit_code is not None:                          # the connection or the shell fails before the command runs
    code = int(exit_code)
    if code != 255 and noise:                      # 255: ssh never connected, so nothing is printed
        sys.stdout.write(noise * repeat)
        sys.stdout.flush()
    sys.stderr.write(f"ssh: connect to host {host} port 22: Connection refused\n" if code == 255
                     else "sh: 1: sh: not found\n")
    sys.exit(code)
if noise:                                          # what the remote login files print before our script runs
    sys.stdout.write(noise * repeat)
    sys.stdout.flush()
home = os.environ["FAKE_SSH_HOME"]
# Two shells, as on a real host: sshd parses the command line with the user's login shell, and the `sh`
# inside the line is the system's sh. FAKE_SSH_LOGIN names the login shell (default: FAKE_SSH_SH, so the
# fake uses one shell for both, as before); the leading sh of the `sh -s` and `sh -c '…'` command lines
# still resolves to FAKE_SSH_SH.
remote_sh = os.environ.get("FAKE_SSH_SH") or (os.path.exists("/bin/dash") and "/bin/dash") or "/bin/sh"
login_sh = os.environ.get("FAKE_SSH_LOGIN") or remote_sh
asked = command                              # the log keeps what Umivo asked for ("sh -s", "sh -c …")
if command == "sh -s":
    command = remote_sh + " -s"
elif command.startswith("sh -c "):
    command = remote_sh + " -c " + command[len("sh -c "):]
env = dict(os.environ)
env["HOME"] = home
env["SHELL"] = login_sh
proc = subprocess.Popen([login_sh, "-c", command], cwd=home, env=env, stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
with open(os.environ["FAKE_SSH_LOG"], "a") as f:
    f.write(json.dumps({"argv": sys.argv, "host": host, "command": asked, "pid": proc.pid}) + "\n")

silent = float(os.environ.get("FAKE_SSH_SILENT") or 0)
if silent > 0 and asked == "sh -s":            # the connection goes silent and ssh gives up
    def silencer():
        """After *silent* seconds: stop relaying, leave a holder that keeps the command's stdin open for 60 s
        (an sshd that has not noticed would), print ssh's own message and exit 255."""
        time.sleep(silent)
        if proc.poll() is None:
            holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                      stdin=proc.stdin, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      start_new_session=True)
            with open(os.environ["FAKE_SSH_LOG"] + ".holder", "a") as f:
                f.write(str(holder.pid) + "\n")
            sys.stderr.write(f"Timeout, server {host} not responding.\n")
            sys.stderr.flush()
            os._exit(255)

    threading.Thread(target=silencer, daemon=True).start()

drop = float(os.environ.get("FAKE_SSH_DROP") or 0)
if drop > 0 and asked == "sh -s":            # only the streaming runner, like a real drop mid-command
    def dropper():
        """The connection goes away after *drop* seconds: ssh prints its own message, ends the session (the
        command's stdin closes, the remote watchdog kills the process group) and exits 255 at once."""
        time.sleep(drop)
        if proc.poll() is None:
            sys.stderr.write(f"Connection to {host} closed by remote host.\n")
            sys.stderr.flush()
            try:
                proc.stdin.close()
            except OSError:
                pass
            os._exit(255)

    threading.Thread(target=dropper, daemon=True).start()

stdin_bytes = [0]
cut = int(os.environ.get("FAKE_SSH_CUT_STDIN") or 0)
cut_here = cut > 0 and asked.startswith("sh -c ")   # fixed scripts (uploads), not the streaming runner
cut_hit = [False]
delay_fixed = float(os.environ.get("FAKE_SSH_DELAY_FIXED") or 0)
if delay_fixed > 0 and asked.startswith("sh -c "):   # only fixed scripts (uploads), not the streaming runner
    time.sleep(delay_fixed)


def stdin_pump():
    """stdin -> the remote command; EOF closes the command's stdin (the remote watchdog kills the group).
    os.read, not the buffered reader: BufferedReader.read(n) on a pipe waits for n bytes or EOF on macOS.
    The bytes relayed are counted, so tests can assert what an upload actually sent. With FAKE_SSH_CUT_STDIN,
    at most that many bytes are relayed and the command's stdin then closes, as a dropped connection does."""
    relayed = 0
    try:
        while True:
            data = os.read(sys.stdin.fileno(), 65536)
            if not data:
                break
            if cut_here:
                if relayed >= cut:
                    break
                data = data[:cut - relayed]
            proc.stdin.write(data)
            proc.stdin.flush()
            stdin_bytes[0] += len(data)
            if cut_here:
                relayed += len(data)
                if relayed >= cut:
                    cut_hit[0] = True
                    break
    except (OSError, ValueError):
        pass
    try:
        proc.stdin.close()
    except (OSError, ValueError):
        pass


def out_pump(src, dst):
    """the command's output -> this process's, until its pipe closes (a background job may keep it open)."""
    try:
        while True:
            data = os.read(src.fileno(), 65536)
            if not data:
                break
            dst.write(data)
            dst.flush()
    except (OSError, ValueError):
        pass


threads = [threading.Thread(target=stdin_pump, daemon=True),
           threading.Thread(target=out_pump, args=(proc.stdout, sys.stdout.buffer), daemon=True),
           threading.Thread(target=out_pump, args=(proc.stderr, sys.stderr.buffer), daemon=True)]
for t in threads:
    t.start()
code = proc.wait()
for t in threads:                     # the child exited: relay what is left, then exit with its code
    t.join()
with open(os.environ["FAKE_SSH_LOG"] + ".io", "a") as f:
    f.write(json.dumps({"pid": proc.pid, "stdin_bytes": stdin_bytes[0]}) + "\n")
if cut_hit[0]:
    # the connection dropped mid-upload: ssh reports it and exits 255, after the remote side saw the cut-off data
    sys.stderr.write(f"Connection to {host} closed by remote host.\n")
    sys.exit(255)
sys.exit(code)
