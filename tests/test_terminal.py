"""Web terminal: local PTY lifecycle and interactive SSH argv."""

import importlib.util
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
spec = importlib.util.spec_from_file_location("agent_terminal", AGENT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


sandbox = tempfile.mkdtemp(prefix="terminal-tests-")

sftp_sample = (
    "sftp> ls -la /home/u\n"
    "drwxr-xr-x    3 user group      4096 Dec 16 12:00 dir\n"
    "-rw-r--r--    1 user group       123 Dec 16 12:00 file.txt\n"
    "lrwxrwxrwx    1 user group         7 Dec 16 12:00 link -> file.txt\n"
)
sftp_entries = agent._parse_sftp_ls(sftp_sample, "/home/u")
check("sftp ls parsed", len(sftp_entries) == 3, sftp_entries)
check("sftp dir path", sftp_entries[0]["kind"] == "dir"
      and sftp_entries[0]["path"] == "/home/u/dir", sftp_entries)
check("sftp link target", any(item["link_target"] == "file.txt" for item in sftp_entries), sftp_entries)
check("sftp parent", agent._sftp_parent("/home/u/dir") == "/home/u", agent._sftp_parent("/home/u/dir"))

class FakeSftpManager:
    def __init__(self):
        self.uploaded = b""
        self.actions = []
    def resolve_host(self, host):
        return {"remote_dir": "/home/u"}
    def sftp(self, host, action, remote_path="", local_path="", recursive=False, **_kwargs):
        self.actions.append((action, remote_path, recursive))
        if action == "list":
            return (
                "sftp dev: exit=0\n--- stdout ---\n"
                + sftp_sample
                + "--- stderr ---\n"
            )
        if action == "upload":
            with open(local_path, "rb") as handle:
                self.uploaded = handle.read()
            return "uploaded"
        if action == "download":
            with open(local_path, "wb") as handle:
                handle.write(b"downloaded")
            return "downloaded"
        return action

class FakeHandler:
    def __init__(self):
        self.app = __import__("types").SimpleNamespace(
            workspace=__import__("types").SimpleNamespace(ssh=FakeSftpManager()),
            terminals=agent.TerminalManager(),
        )
        self.payload = None
        self.error = None
    def _json(self, code, payload):
        self.payload = (code, payload)
    def _error(self, code, message, extra_headers=None):
        self.error = (code, message)

from urllib.parse import urlparse

handler = FakeHandler()
agent.route_get_api_terminal_sftp_list(
    handler,
    agent.WebRequest(parsed=urlparse("/api/terminal/sftp/list?host=dev"), params={}, body={}),
)
check("sftp list route", handler.payload and handler.payload[1]["entries"], handler.payload)

handler = FakeHandler()
agent.route_post_api_terminal_sftp_upload(
    handler,
    agent.WebRequest(parsed=urlparse("/api/terminal/sftp/upload"), params={}, body={
        "host": "dev", "path": "/home/u", "name": "up.txt",
        "data": agent.base64.b64encode(b"upload-body").decode(),
    }),
)
check(
    "sftp upload route",
    handler.payload and handler.payload[1]["path"] == "/home/u/up.txt"
    and handler.app.workspace.ssh.uploaded == b"upload-body",
    handler.payload or handler.error,
)

handler = FakeHandler()
agent.route_post_api_terminal_sftp_upload(
    handler,
    agent.WebRequest(parsed=urlparse("/api/terminal/sftp/upload"), params={}, body={
        "host": "dev", "path": "/home/u", "name": "chunk.txt",
        "data": agent.base64.b64encode(b"abc").decode(),
        "offset": 0, "final": False,
    }),
)
chunk_id = (handler.payload[1].get("upload_id") if handler.payload else "")
check("sftp chunk upload starts", bool(chunk_id), handler.payload or handler.error)
check(
    "sftp chunk upload not sent before final",
    handler.app.workspace.ssh.uploaded == b"",
    handler.app.workspace.ssh.uploaded,
)
agent.route_post_api_terminal_sftp_upload(
    handler,
    agent.WebRequest(parsed=urlparse("/api/terminal/sftp/upload"), params={}, body={
        "upload_id": chunk_id,
        "data": agent.base64.b64encode(b"def").decode(),
        "offset": 3, "final": True,
    }),
)
check(
    "sftp chunk upload finishes",
    handler.payload and handler.payload[1]["size"] == 6
    and handler.app.workspace.ssh.uploaded == b"abcdef",
    handler.payload or handler.error,
)

handler = FakeHandler()
agent.route_post_api_terminal_sftp_download(
    handler,
    agent.WebRequest(parsed=urlparse("/api/terminal/sftp/download"), params={}, body={
        "host": "dev", "path": "/home/u/down.txt",
    }),
)
check(
    "sftp download route",
    handler.payload and agent.base64.b64decode(handler.payload[1]["data"]) == b"downloaded",
    handler.payload or handler.error,
)

handler = FakeHandler()
agent.route_post_api_terminal_sftp_mkdir(
    handler,
    agent.WebRequest(parsed=urlparse("/api/terminal/sftp/mkdir"), params={}, body={
        "host": "dev", "path": "/home/u/new",
    }),
)
check("sftp mkdir route", handler.payload and handler.payload[0] == 200, handler.payload or handler.error)

handler = FakeHandler()
agent.route_post_api_terminal_sftp_remove(
    handler,
    agent.WebRequest(parsed=urlparse("/api/terminal/sftp/remove"), params={}, body={
        "host": "dev", "path": "/home/u/dir", "recursive": True,
    }),
)
check(
    "sftp remove route",
    handler.payload and handler.app.workspace.ssh.actions[-1] == ("remove", "/home/u/dir", True),
    handler.payload or handler.error,
)

if os.name == "nt":
    if not agent._windows_conpty_available():
        print("skip Windows terminal tests (ConPTY unavailable)")
        print()
        print("FAILURES: none")
        raise SystemExit(0)
    shell_path = agent.detect_shell_state("auto").current.path
    manager = agent.TerminalManager()
    session = manager.open_local(
        cwd=sandbox, shell_path=shell_path, cols=80, rows=24
    )
    time.sleep(0.8)
    session.write(b"echo CONPTY_OK\r\n")
    time.sleep(1.0)
    sub, chunks, gap, alive, _code = session.subscribe(0)
    output = b"".join(chunk for _seq, chunk in chunks)
    check("ConPTY local pty born alive", alive is True, session.snapshot())
    check("ConPTY local pty output", b"CONPTY_OK" in output, output[-1000:])
    check("ConPTY snapshot has no gap", gap is False, gap)
    session.resize(100, 40)
    check("ConPTY resize", session.snapshot()["cols"] == 100, session.snapshot())
    session.unsubscribe(sub)
    session.close()
    check("ConPTY closes", session.snapshot()["alive"] is False, session.snapshot())
    manager.close_all()
    print()
    print("FAILURES:", failures if failures else "none")
    if failures:
        raise SystemExit(1)
    raise SystemExit(0)

if os.name != "posix":
    print("skip terminal pty tests (no PTY backend)")
    print()
    print("FAILURES: none")
    raise SystemExit(0)
bindir = os.path.join(sandbox, "bin")
os.makedirs(bindir)
args_log = os.path.join(sandbox, "ssh-args")
fake_ssh = os.path.join(bindir, "ssh")
with open(fake_ssh, "w", encoding="utf-8") as handle:
    handle.write(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$@\" > \"$SSH_ARGS_LOG\"\n"
        "printf 'SSH_FAKE_READY\\n'\n"
        "cat\n"
    )
os.chmod(fake_ssh, os.stat(fake_ssh).st_mode | stat.S_IXUSR)
old_path = os.environ.get("PATH", "")
os.environ["PATH"] = bindir + os.pathsep + old_path
os.environ["SSH_ARGS_LOG"] = args_log

manager = agent.TerminalManager()
local = manager.open_local(
    cwd=sandbox, shell_path=agent.shutil.which("sh") or "/bin/sh", cols=80, rows=24
)
local.write(b"printf 'LOCAL_OK\\n'\n")
time.sleep(0.4)
local_sub, local_chunks, local_gap, local_alive, _code = local.subscribe(0)
local_output = b"".join(chunk for _seq, chunk in local_chunks)
check("local pty born alive", local_alive is True, local.snapshot())
check("local pty output", b"LOCAL_OK" in local_output, local_output[-500:])
check("local pty snapshot has no gap", local_gap is False, local_gap)
local.resize(100, 40)
check("local pty resize", local.snapshot()["cols"] == 100, local.snapshot())
local.unsubscribe(local_sub)
local.close()
check("local pty closes", local.snapshot()["alive"] is False, local.snapshot())

ssh_host = {
    "alias": "dev",
    "host": "example.test",
    "user": "tester",
    "port": 2222,
    "identity_file": "",
    "known_hosts": "",
    "strict_host_key_checking": "yes",
    "proxy_jump": "",
    "remote_dir": "",
    "remote_shell": "posix",
    "read_only": False,
    "timeout": 30,
    "password_env": "",
    "password": "",
}
ssh_manager = agent.SshManager(
    {"dev": ssh_host}, default_host="dev", control_dir=os.path.join(sandbox, "control")
)
argv, env = ssh_manager.interactive_argv(ssh_manager.resolve_host("dev"))
check("interactive ssh uses -tt", "-tt" in argv, argv)
check("interactive ssh target last", argv[-1] == "tester@example.test", argv)
check("interactive ssh sets TERM", bool(env.get("TERM")), env.get("TERM"))
with open(args_log, "w", encoding="utf-8") as handle:
    handle.write("")

ssh_session = manager.open_ssh(ssh_manager, host_name="dev", cols=90, rows=28)
time.sleep(0.5)
ssh_session.write(b"hello ssh\n")
time.sleep(0.5)
ssh_sub, ssh_chunks, _gap, ssh_alive, _code = ssh_session.subscribe(0)
ssh_output = b"".join(chunk for _seq, chunk in ssh_chunks)
check("webssh pty starts fake ssh", ssh_alive is True, ssh_session.snapshot())
check("webssh receives remote output", b"SSH_FAKE_READY" in ssh_output, ssh_output[-500:])
check("webssh forwards input", b"hello ssh" in ssh_output, ssh_output[-500:])
ssh_args = Path(args_log).read_text(encoding="utf-8").splitlines()
check("webssh no empty command argument", ssh_args[-1] == "tester@example.test", ssh_args)
check("webssh keeps tty flag", "-tt" in ssh_args, ssh_args)
ssh_session.unsubscribe(ssh_sub)
manager.close(ssh_session.id)

read_only = dict(ssh_host)
read_only["read_only"] = True
read_only_manager = agent.SshManager({"ro": read_only}, default_host="ro")
try:
    manager.open_ssh(read_only_manager, host_name="ro", cols=80, rows=24)
    check("webssh rejects read-only host", False)
except agent.ToolError as exc:
    check("webssh rejects read-only host", "read-only" in str(exc), str(exc))

try:
    manager.open_ssh(ssh_manager, host_name="missing", cols=80, rows=24)
    check("webssh rejects unknown host", False)
except agent.ToolError as exc:
    check("webssh rejects unknown host", "unknown" in str(exc), str(exc))

manager.close_all()
os.environ["PATH"] = old_path
print()
print("FAILURES:", failures if failures else "none")
if failures:
    raise SystemExit(1)
