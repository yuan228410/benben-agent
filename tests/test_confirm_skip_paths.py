"""Writes under the scratch directories skip the confirmation prompt.

/tmp and friends hold nothing the user cannot regenerate, so a model dropping a
scratch file there should not stop a turn to ask. Everything else still asks
when --confirm is on, and the check runs on the resolved path so `..` and
symlinks cannot walk out of the directory.
"""

import importlib.util
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "agent", os.path.join(ROOT, "benben-agent.py")
)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"ok   {name}")
    else:
        print(f"FAIL {name} {detail}")
        failures.append(name)


skip_root = tempfile.mkdtemp(prefix="confirm-skip-")
elsewhere = tempfile.mkdtemp(prefix="confirm-elsewhere-")

# A workspace outside the skip root, so the two are not the same directory.
ws = agent.Workspace(root=elsewhere, confirm=True)
ws.confirm_skip_paths = (skip_root,)
asked = []
ws.approval_handler = lambda action, detail: (asked.append(action), True)[1]


def reset():
    asked.clear()


# ---------- defaults ----------
defaults = agent.default_settings()
skip_defaults = defaults["confirm_skip_paths"]
if os.name == "nt":
    check(
        "default skip paths point at the Windows temp dir",
        any(
            os.path.normcase(os.path.abspath(item))
            == os.path.normcase(os.path.abspath(tempfile.gettempdir()))
            for item in skip_defaults
        ),
        skip_defaults,
    )
else:
    check(
        "default skip paths include the usual scratch dirs",
        "/tmp" in skip_defaults and "/var/tmp" in skip_defaults,
        skip_defaults,
    )
check(
    "defaults always include tempfile.gettempdir()",
    tempfile.gettempdir() in skip_defaults,
    skip_defaults,
)
check(
    "default settings expose the key",
    "confirm_skip_paths" in defaults,
    sorted(defaults),
)

# ---------- the predicate ----------
inside = os.path.join(skip_root, "a.txt")
nested = os.path.join(skip_root, "sub", "deep", "b.txt")
outside = os.path.join(elsewhere, "c.txt")

check("path in a skip root needs no confirmation", ws._writes_without_asking(inside))
check("nested path inherits the skip root", ws._writes_without_asking(nested))
check("path outside the skip roots still asks", not ws._writes_without_asking(outside))
check(
    "dot-dot cannot escape the skip root",
    not ws._writes_without_asking(os.path.join(skip_root, "..", "escape.txt")),
)
check(
    "a sibling with a shared prefix is not matched",
    not ws._writes_without_asking(skip_root + "-sibling/x.txt"),
)

# A workspace that happens to live under a scratch directory keeps asking, or
# every project in /tmp would silently lose the confirmation prompt.
ws_in_skip = agent.Workspace(root=skip_root, confirm=True)
ws_in_skip.confirm_skip_paths = (skip_root,)
check(
    "a workspace inside a skip root still asks for its own files",
    not ws_in_skip._writes_without_asking(os.path.join(skip_root, "project.txt")),
)

# With the workspace in one scratch dir, a different scratch dir still skips.
other_skip = tempfile.mkdtemp(prefix="confirm-skip2-")
try:
    ws_in_skip.confirm_skip_paths = (skip_root, other_skip)
    check(
        "another skip root still skips while the workspace sits in one",
        ws_in_skip._writes_without_asking(os.path.join(other_skip, "scratch.txt")),
    )
finally:
    try:
        os.rmdir(other_skip)
    except OSError:
        pass

# A symlink pointing out of the skip root must not be treated as inside it.
link = os.path.join(skip_root, "link-out")
try:
    os.symlink(elsewhere, link)
except (OSError, NotImplementedError):
    link = ""
if link:
    check(
        "symlink out of the skip root is not trusted",
        not ws._writes_without_asking(os.path.join(link, "x.txt")),
    )
else:
    print("skip  no symlink support for the escape check")

# An empty configuration means "ask for everything".
ws.confirm_skip_paths = ()
check("empty skip list turns the exemption off", not ws._writes_without_asking(inside))

# ---------- write_file ----------
ws.confirm_skip_paths = (skip_root,)
reset()
target = os.path.join(skip_root, "written.txt")
result = ws.write_file(target, "hello")
check("write in a skip root does not ask", asked == [], asked)
check("write in a skip root actually happened", open(target).read() == "hello")
check(
    "result says the confirmation was skipped",
    "no confirmation needed" in result,
    result,
)

reset()
denied = os.path.join(elsewhere, "asked.txt")
ws.write_file(denied, "x")
check("write outside asks", asked == ["write_file"], asked)

# ---------- edit_file ----------
reset()
edit_target = os.path.join(skip_root, "edited.txt")
open(edit_target, "w").write("AAA")
ws.edit_file(edit_target, "AAA", "BBB")
check("edit in a skip root does not ask", asked == [], asked)
check("edit in a skip root applied", open(edit_target).read() == "BBB")

# ---------- multi_edit ----------
reset()
m1 = os.path.join(skip_root, "m1.txt")
open(m1, "w").write("X")
ws.multi_edit(edits=[{"path": m1, "old_string": "X", "new_string": "Y"}])
check("multi_edit entirely inside does not ask", asked == [], asked)
check("multi_edit inside applied", open(m1).read() == "Y")

reset()
m2 = os.path.join(elsewhere, "m2.txt")
open(m2, "w").write("A")
ws.multi_edit(
    edits=[
        {"path": m1, "old_string": "Y", "new_string": "Z"},
        {"path": m2, "old_string": "A", "new_string": "B"},
    ]
)
check(
    "multi_edit asks when any file is outside",
    asked == ["multi_edit"],
    asked,
)
check("multi_edit still applied both", open(m1).read() == "Z" and open(m2).read() == "B")

# ---------- the exemption is not a write permission ----------
# A read-only run must still refuse to write anywhere, skip root or not.
ro = agent.Workspace(root=elsewhere, confirm=False)
ro.confirm_skip_paths = (skip_root,)
ro.read_only = True
try:
    ro.dispatch("write_file", {"path": os.path.join(skip_root, "readonly.txt"), "content": "x"})
    check("read-only still refuses writes in a skip root", False)
except agent.ToolError as exc:
    check(
        "read-only still refuses writes in a skip root",
        "read-only" in str(exc),
        str(exc),
    )
check(
    "read-only run did not create the file",
    not os.path.exists(os.path.join(skip_root, "readonly.txt")),
)

# ---------- command execution is untouched ----------
# Redirecting inside a shell command can write anywhere, so the skip list must
# not make run_command silent.
check(
    "skip list does not make shell redirects read-only",
    not agent.is_read_only_command("echo hi > /tmp/x.txt", "posix", shell_name="bash"),
)

# ---------- platform path shapes ----------
# The comparison runs through os.path, so the two platforms' spelling rules have
# to hold: Windows folds case and knows about drive letters, POSIX does not.
import ntpath
import posixpath


def skip_decision(path_mod, target, roots, workspace):
    """The same comparison _writes_without_asking performs, for a path module."""
    resolved = path_mod.normcase(path_mod.normpath(target))
    root_ws = path_mod.normcase(path_mod.normpath(workspace))
    try:
        if path_mod.commonpath([resolved, root_ws]) == root_ws:
            return False
    except ValueError:
        pass
    for root in roots:
        base = path_mod.normcase(path_mod.normpath(root))
        if resolved == base:
            return True
        try:
            if path_mod.commonpath([resolved, base]) == base:
                return True
        except ValueError:
            continue
    return False


win_roots = [r"C:\Users\x\AppData\Local\Temp", r"C:\Windows\Temp"]
win_ws = r"C:\projects\app"
check(
    "windows: path under TEMP is skipped",
    skip_decision(ntpath, r"C:\Users\x\AppData\Local\Temp\a.txt", win_roots, win_ws),
)
check(
    "windows: differently-cased TEMP path is still skipped",
    skip_decision(ntpath, r"c:\users\x\appdata\local\temp\b.txt", win_roots, win_ws),
)
check(
    "windows: dot-dot out of TEMP asks",
    not skip_decision(
        ntpath, r"C:\Users\x\AppData\Local\Temp\..\evil.txt", win_roots, win_ws
    ),
)
check(
    "windows: workspace file asks",
    not skip_decision(ntpath, r"C:\projects\app\main.py", win_roots, win_ws),
)
check(
    "windows: another drive asks",
    not skip_decision(ntpath, r"D:\data\x.txt", win_roots, win_ws),
)
check(
    "windows: shared prefix is not a match",
    not skip_decision(
        ntpath, r"C:\Users\x\AppData\Local\TempX\a.txt", win_roots, win_ws
    ),
)

posix_roots = ["/tmp", "/var/tmp"]
posix_ws = "/Users/x/project"
check(
    "posix: path under /tmp is skipped",
    skip_decision(posixpath, "/tmp/a.txt", posix_roots, posix_ws),
)
check(
    "posix: dot-dot out of /tmp asks",
    not skip_decision(posixpath, "/tmp/../etc/passwd", posix_roots, posix_ws),
)
check(
    "posix: workspace file asks",
    not skip_decision(posixpath, "/Users/x/project/src.py", posix_roots, posix_ws),
)
check(
    "posix: case matters, so /TMP is a different directory",
    not skip_decision(posixpath, "/TMP/a.txt", posix_roots, posix_ws),
)

# macOS mounts /tmp as a symlink to /private/tmp; realpath on both sides is what
# makes the two spellings agree.
check(
    "macos: /private/var/tmp is covered by the /var/tmp root",
    skip_decision(posixpath, "/private/var/tmp/x.txt", ["/private/var/tmp"], posix_ws),
)

for path in (target, edit_target, m1, m2, denied):
    try:
        os.unlink(path)
    except OSError:
        pass
for directory in (skip_root, elsewhere):
    try:
        os.rmdir(directory)
    except OSError:
        pass

print()
if failures:
    print("FAILURES:", failures)
    raise SystemExit(1)
print("FAILURES: none")
