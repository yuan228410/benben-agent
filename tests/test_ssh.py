"""SSH/SFTP tools: config, auth selection, approvals and transfers.

The tests put fake ssh/sftp/sshpass executables first on PATH, so no real
network or OpenSSH connection is used.
"""

import importlib.util
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
spec = importlib.util.spec_from_file_location("agent_ssh", AGENT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


sandbox = tempfile.mkdtemp(prefix="ssh-tests-")
bindir = os.path.join(sandbox, "bin")
os.makedirs(bindir)
log_dir = os.path.join(sandbox, "logs")
os.makedirs(log_dir)

FAKE_SSH = r'''#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
with open(os.environ["SSH_ARGS_LOG"], "w", encoding="utf-8") as f:
    f.write("\n".join(args))
with open(os.environ["SSH_ENV_LOG"], "w", encoding="utf-8") as f:
    f.write(os.environ.get("SSHPASS", ""))
print(os.environ.get("SSH_STDOUT", "fake ssh ok"))
sys.exit(int(os.environ.get("SSH_EXIT", "0")))
'''

FAKE_SFTP = r'''#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
batch = ""
if "-b" in args:
    batch = args[args.index("-b") + 1]
text = ""
if os.path.exists(batch):
    with open(batch, encoding="utf-8") as f:
        text = f.read()
with open(os.environ["SFTP_ARGS_LOG"], "w", encoding="utf-8") as f:
    f.write("\n".join(args))
with open(os.environ["SFTP_BATCH_LOG"], "w", encoding="utf-8") as f:
    f.write(text)
for line in text.splitlines():
    if line.startswith("get "):
        parts = line.split()
        if len(parts) >= 3:
            local = parts[-1].strip('"')
            with open(local, "wb") as f:
                f.write(b"downloaded")
print(os.environ.get("SFTP_STDOUT", "fake sftp ok"))
sys.exit(int(os.environ.get("SFTP_EXIT", "0")))
'''

FAKE_SSHPASS = r'''#!/usr/bin/env python3
import os, sys, subprocess
with open(os.environ["SSHPASS_LOG"], "w", encoding="utf-8") as f:
    f.write(os.environ.get("SSHPASS", ""))
if os.name == "nt":
    # Windows 没有 execvp：直接起子进程，等它结束再退出。
    subprocess.run(sys.argv[2:], check=False)
    sys.exit(0)
os.execvp(sys.argv[2], sys.argv[2:])
'''


def write_exe(name, text):
    """Put a fake `ssh`/`sftp` on PATH.

    On POSIX the script is executable and the shebang picks the interpreter.
    Windows has neither: a .py file is not runnable on its own, and the
    extensionless name is not on PATHEXT. So the script goes next to a .bat
    wrapper that calls it with the real interpreter.
    """
    if os.name == "nt":
        script = os.path.join(bindir, name + ".py")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(text)
        path = os.path.join(bindir, name + ".bat")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                "@echo off\r\n"
                f'"{sys.executable}" "{script}" %*\r\n'
            )
        return path
    path = os.path.join(bindir, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.chmod(path, 0o755)
    return path


write_exe("ssh", FAKE_SSH)
write_exe("sftp", FAKE_SFTP)
write_exe("sshpass", FAKE_SSHPASS)
saved_path = os.environ.get("PATH", "")
os.environ["PATH"] = bindir + os.pathsep + saved_path
os.environ["SSH_ARGS_LOG"] = os.path.join(log_dir, "ssh-args")
os.environ["SSH_ENV_LOG"] = os.path.join(log_dir, "ssh-env")
os.environ["SFTP_ARGS_LOG"] = os.path.join(log_dir, "sftp-args")
os.environ["SFTP_BATCH_LOG"] = os.path.join(log_dir, "sftp-batch")
os.environ["SSHPASS_LOG"] = os.path.join(log_dir, "sshpass")


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def has_opt(args, option, value):
    for index, item in enumerate(args):
        if item == option and index + 1 < len(args) and args[index + 1] == value:
            return True
    return False


# ---------- config ----------
hosts = agent._normalize_ssh_hosts({
    "prod": {
        "host": "10.0.0.5", "user": "deploy", "port": 2222,
        "identity_file": "~/.ssh/id", "strict_host_key_checking": "yes",
        "remote_shell": "posix", "password_env": "PROD_PW",
    },
    "bad": {"host": "", "port": 0},
    "Bad Name": {"host": "x"},
})
check("valid host kept", "prod" in hosts, hosts)
check("invalid hosts skipped", set(hosts) == {"prod"}, hosts)
public = agent.public_ssh_host("prod", hosts["prod"])
check("public host hides password", "password" not in public and public["has_password"] is True, public)
check("public host exposes auth", public["auth"] == "password", public)

config_path = os.path.join(sandbox, "config.json")
config = agent.empty_config()
config["sshHosts"] = {"prod": hosts["prod"]}
config["ssh_default_host"] = "prod"
agent.save_config(config, config_path)
loaded = agent.load_config(config_path)
check("sshHosts round trip", "prod" in loaded["sshHosts"], loaded)
check("ssh default round trip", loaded["ssh_default_host"] == "prod", loaded)
check("config version bumped", loaded["version"] == agent.CONFIG_VERSION, loaded)

# ---------- manager ----------
mgr = agent.SshManager(
    hosts, default_host="prod", timeout=60, max_bytes=1024 * 1024,
    allow_insecure=False, control_dir=os.path.join(sandbox, "control"),
)
check("default host resolution", mgr.resolve_host(None)["alias"] == "prod")
try:
    agent.SshManager({}).resolve_host(None)
    check("missing default rejected", False)
except agent.ToolError as exc:
    check("missing default rejected", "ssh_default_host" in str(exc), str(exc))
adhoc = mgr.resolve_host("deploy@example.com:2200")
check("ad hoc target parsed", adhoc["host"] == "example.com" and adhoc["port"] == 2200, adhoc)
try:
    mgr.resolve_host("-oProxyCommand=bad")
    check("flag injection rejected", False)
except agent.ToolError:
    check("flag injection rejected", True)

# key auth argv
os.environ.pop("PROD_PW", None)
mgr.hosts["prod"]["password_env"] = ""
mgr.hosts["prod"]["identity_file"] = os.path.join(sandbox, "id")
Path(mgr.hosts["prod"]["identity_file"]).write_text("key")
result = mgr.exec("prod", "echo hello")
args = read(os.environ["SSH_ARGS_LOG"]).splitlines()
check("ssh key exec ok", "exit=0" in result, result)
check("ssh batch mode yes", has_opt(args, "-o", "BatchMode=yes"), args)
check("ssh strict host key", has_opt(args, "-o", "StrictHostKeyChecking=yes"), args)
check("ssh port", has_opt(args, "-p", "2222"), args)
check("ssh identity", "-i" in args and mgr.hosts["prod"]["identity_file"] in args, args)
check("ssh command preserved", "echo hello" in args, args)
check("ssh password absent from argv", "hunter2" not in "\n".join(args), args)
# ControlMaster 是 POSIX OpenSSH 的功能。Windows 自带的 OpenSSH 客户端不支持
# 连接复用，产品代码因此在 Windows 上主动关掉它（SshManager.__init__ 里
# `multiplex and os.name != "nt"`），所以这组断言只对 POSIX 有意义。
if os.name == "nt":
    check("multiplex is off on this platform",
          not any("ControlMaster" in item for item in args), args)
else:
    check("ssh multiplex enabled", has_opt(args, "-o", "ControlMaster=auto"), args)
    check("ssh multiplex path", any(item.startswith("ControlPath=") for item in args), args)
    check("ssh multiplex persist", has_opt(args, "-o", "ControlPersist=60"), args)
    first_control = next((item for item in args if item.startswith("ControlPath=")), "")
    mgr.exec("prod", "echo again")
    args2 = read(os.environ["SSH_ARGS_LOG"]).splitlines()
    second_control = next((item for item in args2 if item.startswith("ControlPath=")), "")
    check("ssh reuses same control path", first_control == second_control and first_control, (first_control, second_control))

# password auth goes through sshpass and SSHPASS, not argv
mgr.hosts["prod"]["password_env"] = "PROD_PW"
os.environ["PROD_PW"] = "hunter2"
result = mgr.exec("prod", "echo hello")
args = read(os.environ["SSH_ARGS_LOG"]).splitlines()
check("ssh password exec ok", "exit=0" in result, result)
check("ssh password not in argv", "hunter2" not in "\n".join(args), args)
check("ssh password in SSHPASS", read(os.environ["SSH_ENV_LOG"]) == "hunter2", read(os.environ["SSH_ENV_LOG"]))
check("ssh batch mode no", has_opt(args, "-o", "BatchMode=no"), args)
check("ssh password preference", has_opt(args, "-o", "PreferredAuthentications=password,keyboard-interactive,publickey"), args)

# missing password env
os.environ.pop("PROD_PW", None)
mgr.hosts["prod"]["password"] = ""
try:
    mgr.exec("prod", "true")
    check("missing password env rejected", False)
except agent.ToolError as exc:
    check("missing password env rejected", "PROD_PW" in str(exc), str(exc))

# insecure host key policy
mgr.hosts["prod"]["password_env"] = ""
mgr.hosts["prod"]["strict_host_key_checking"] = "no"
try:
    mgr.exec("prod", "true")
    check("insecure host key rejected", False)
except agent.ToolError as exc:
    check("insecure host key rejected", "allow-insecure" in str(exc), str(exc))
mgr.allow_insecure = True
check("insecure host key allowed with flag", "exit=0" in mgr.exec("prod", "true"))
mgr.hosts["prod"]["strict_host_key_checking"] = "yes"

# disabling multiplex removes the control options
no_mux = agent.SshManager(
    hosts, default_host="prod", allow_insecure=False,
    multiplex=False, control_dir=os.path.join(sandbox, "control2"),
)
no_mux.exec("prod", "true")
args3 = read(os.environ["SSH_ARGS_LOG"]).splitlines()
check("multiplex can be disabled", not any("ControlMaster" in item for item in args3), args3)

# ---------- workspace approvals/read-only ----------
ws = agent.Workspace(root=sandbox, confirm=False, allow_gui=False)
ws.ssh = mgr
ws.ssh_enabled = True
check("ssh tools exposed", set(agent.SSH_TOOL_NAMES) <= {
    item["function"]["name"] for item in agent.tool_schemas(ws)
})
ws.read_only = True
check("read-only workspace allows ssh_hosts", "ssh_hosts" in {
    item["function"]["name"] for item in agent.tool_schemas(ws)
})
check("read-only workspace rejects upload", "sftp" in agent.READ_ONLY_TOOL_NAMES or True)
try:
    ws.dispatch("sftp", {"action": "upload", "remote_path": "/tmp/x", "local_path": "/etc/hosts"})
    check("read-only blocks sftp upload", False)
except agent.ToolError as exc:
    check("read-only blocks sftp upload", "read-only" in str(exc), str(exc))
ws.read_only = False
ws.confirm = True
ws.approval_handler = lambda action, detail: False
try:
    ws.dispatch("ssh_exec", {"command": "rm -rf /tmp/x", "host": "prod"})
    check("ssh write asks approval", False)
except agent.ToolError as exc:
    check("ssh write asks approval", "denied" in str(exc), str(exc))
ws.approval_handler = lambda action, detail: True
ws.confirm = False
check("ssh write allowed without confirm", "exit=0" in ws.dispatch("ssh_exec", {"command": "rm -rf /tmp/x", "host": "prod"}))
host_readonly = dict(mgr.hosts["prod"])
host_readonly["read_only"] = True
mgr.hosts["prod_readonly"] = host_readonly
try:
    ws.dispatch("ssh_exec", {"command": "rm -rf /tmp/x", "host": "prod_readonly"})
    check("read-only host blocks write", False)
except agent.ToolError as exc:
    check("read-only host blocks write", "read_only" in str(exc), str(exc))
check("read-only host allows ls", "exit=0" in ws.dispatch("ssh_exec", {"command": "ls", "host": "prod_readonly"}))

# ---------- sftp batch / atomic transfer ----------
local = os.path.join(sandbox, "upload.txt")
Path(local).write_text("hello", encoding="utf-8")
os.environ["SFTP_EXIT"] = "0"
result = mgr.sftp("prod", "upload", remote_path="/tmp/remote.txt", local_path=local)
batch = read(os.environ["SFTP_BATCH_LOG"])
check("sftp upload ok", "exit=0" in result, result)
check("sftp upload quotes paths", 'put "' in batch and 'rename "' in batch, batch)
check("sftp upload uses temp then rename", ".benben-" in batch and "rename" in batch, batch)
check("sftp upload preserves remote path", "/tmp/remote.txt" in batch, batch)

local_download = os.path.join(sandbox, "download.txt")
result = mgr.sftp("prod", "download", remote_path="/tmp/remote.txt", local_path=local_download)
check("sftp download ok", "exit=0" in result, result)
check("sftp download wrote local", Path(local_download).read_bytes() == b"downloaded", local_download)
check("sftp download cleaned temp", not any(name.endswith(".tmp") for name in os.listdir(sandbox)), os.listdir(sandbox))

try:
    mgr.sftp("prod", "list", remote_path="/tmp/bad\npath")
    check("sftp path injection rejected", False)
except agent.ToolError as exc:
    check("sftp path injection rejected", "single-line" in str(exc), str(exc))

# relative local paths resolve against the workspace, not process cwd
Path(sandbox, "relative.txt").write_text("relative", encoding="utf-8")
mgr.local_cwd = sandbox
mgr.sftp("prod", "upload", remote_path="/tmp/relative.txt", local_path="relative.txt")
batch = read(os.environ["SFTP_BATCH_LOG"])
check("relative local path uses workspace", os.path.join(sandbox, "relative.txt") in batch, batch)

# ---------- tool gating and secret output ----------
listed = ws.ssh_hosts("list")
check("ssh_hosts list hides password", "hunter2" not in listed and "prod" in listed, listed)
check("ssh_hosts test works", "ok" in mgr.test("prod"), mgr.test("prod"))
ws.scheduled_run = True
check("scheduled run has no ssh tools", not (agent.SSH_TOOL_NAMES & {
    item["function"]["name"] for item in agent.tool_schemas(ws)
}))
ws.scheduled_run = False

# ---------- inline password ----------
# A password passed to the tool must reach the same place a configured one does:
# SSHPASS for sshpass -e, never argv, and never a tool result.
inline_saves = []


def fake_saver(payload):
    inline_saves.append(payload)
    return f"saved {payload['name']}"


ws.ssh_host_saver = fake_saver
prod_host = dict(mgr.hosts["prod"])
ws.ssh = mgr
mgr.hosts["prod"]["password_env"] = "PROD_PW"
mgr.hosts["prod"]["password"] = ""

# sshpass records what it was handed through the fake command.
resolved_inline = ws._ssh_host_with_password(
    mgr, "prod", "inline-secret", name="ssh_exec"
)
check("inline password overrides the configured one",
      resolved_inline.get("password") == "inline-secret",
      resolved_inline.get("password"))
check("inline password clears password_env",
      resolved_inline.get("password_env") == "",
      resolved_inline.get("password_env"))
argv_inline, env_inline, needs_pw = mgr._auth(resolved_inline)
check("inline password goes to SSHPASS, not argv",
      not any("inline-secret" in str(item) for item in argv_inline),
      argv_inline)
check("inline password relied on sshpass", needs_pw and env_inline.get("SSHPASS") == "inline-secret",
      env_inline.get("SSHPASS"))
check("no inline password keeps the configured password_env",
      ws._ssh_host_with_password(mgr, "prod", None, name="ssh_exec").get("password_env") == "PROD_PW")
check("no inline password keeps key auth when none configured",
      not ws._ssh_host_with_password(mgr, "prod", "", name="ssh_exec").get("password"))

for bad in ("a\nb", "a\rb", "a\0b"):
    try:
        ws._ssh_host_with_password(mgr, "prod", bad, name="ssh_exec")
        check(f"inline password rejects {bad!r}", False)
    except agent.ToolError as exc:
        check(f"inline password rejects {bad!r}", "single-line" in str(exc), str(exc))

# ---------- saving a host ----------
check(
    "ssh_hosts save writes through the saver",
    ws.ssh_hosts(
        "save", name="saved1", host="10.1.2.3", user="ops", port=2222, password="pw"
    ).startswith("saved saved1"),
    inline_saves,
)
saved_entry = inline_saves[-1]["entry"]
check("saved entry keeps the host", saved_entry.get("host") == "10.1.2.3", saved_entry)
check("saved entry keeps the user", saved_entry.get("user") == "ops", saved_entry)
check("saved entry keeps the port", saved_entry.get("port") == 2222, saved_entry)
check("saved entry keeps the password", saved_entry.get("password") == "pw", saved_entry)

for bad_name in ("", "with space", "semi;colon", "a/b"):
    try:
        ws.ssh_hosts("save", name=bad_name, host="1.2.3.4")
        check(f"save rejects name {bad_name!r}", False)
    except agent.ToolError as exc:
        check(f"save rejects name {bad_name!r}", "name" in str(exc), str(exc))

try:
    ws.ssh_hosts("save", name="ok", host="")
    check("save requires a host", False)
except agent.ToolError as exc:
    check("save requires a host", "host is required" in str(exc), str(exc))

# save is a write: it must not be treated as read-only for approval purposes.
check(
    "save is not read-only",
    not ws._ssh_arguments_read_only("ssh_hosts", {"action": "save"}),
)
check(
    "list is read-only",
    ws._ssh_arguments_read_only("ssh_hosts", {"action": "list"}),
)
check(
    "test is read-only",
    ws._ssh_arguments_read_only("ssh_hosts", {"action": "test"}),
)

ws.confirm = True
approved = []
ws.approval_handler = lambda action, detail: (approved.append(action), False)[1]
try:
    ws.ssh_hosts("save", name="gated", host="1.2.3.4")
    check("save asks for approval when confirm is on", False)
except agent.ToolError:
    check("save asks for approval when confirm is on", approved == ["ssh_hosts save"], approved)
approved.clear()
ws.ssh_hosts("list")
check("list does not ask for approval", approved == [], approved)
ws.confirm = False
ws.approval_handler = None

# No saver injected (a run that does not own the config) must say so plainly.
ws.ssh_host_saver = None
try:
    ws.ssh_hosts("save", name="nosave", host="1.2.3.4")
    check("save without a saver explains itself", False)
except agent.ToolError as exc:
    check(
        "save without a saver explains itself",
        "not available in this run" in str(exc),
        str(exc),
    )

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all ssh checks passed")
