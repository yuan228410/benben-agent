"""GUI backend capabilities, safety gates and new computer-use tools.

No real display is required: platform helpers and action backends are stubbed.
"""

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
import importlib.util

spec = importlib.util.spec_from_file_location("agent_gui_backends", AGENT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def caps(**overrides):
    values = {
        "backend": True, "capture": True, "input": True, "windows": True,
        "clipboard": True, "scroll": True, "drag": True, "window_capture": True,
        "region_capture": True, "window_actions": True, "multi_monitor": True,
        "accessibility": True, "ocr": True,
    }
    values.update(overrides)
    return values


# ---------- backend detection ----------
# 这些断言讲的是 X11/Wayland 的后端选择，Windows 上永远走 "windows" 分支，
# 与 DISPLAY 无关，在那儿没有意义。
if os.name == "nt":
    check("windows backend is detected", agent.detect_gui_backend_name() == "windows",
          agent.detect_gui_backend_name())
else:
    saved_display = os.environ.get("DISPLAY")
    saved_wayland = os.environ.get("WAYLAND_DISPLAY")
    saved_which = agent._has_command
    try:
        os.environ.pop("DISPLAY", None)
        os.environ.pop("WAYLAND_DISPLAY", None)
        check("no display means no backend", agent.detect_gui_backend_name() is None)
        os.environ["WAYLAND_DISPLAY"] = "wayland-0"
        agent._has_command = lambda name: name == "grim"
        check("wayland only backend", agent.detect_gui_backend_name() == "wayland")
        os.environ["DISPLAY"] = ":1"
        check("x11 wins when DISPLAY exists", agent.detect_gui_backend_name() == "x11")
    finally:
        agent._has_command = saved_which
        if saved_display is None:
            os.environ.pop("DISPLAY", None)
        else:
            os.environ["DISPLAY"] = saved_display
        if saved_wayland is None:
            os.environ.pop("WAYLAND_DISPLAY", None)
        else:
            os.environ["WAYLAND_DISPLAY"] = saved_wayland

# ---------- schema exposure ----------
base = tempfile.mkdtemp(prefix="gui-backends-")
ws = agent.Workspace(root=base, confirm=False, allow_gui=True)
saved_caps = agent.gui_capabilities
try:
    agent.gui_capabilities = lambda: caps()
    names = {item["function"]["name"] for item in agent.tool_schemas(ws)}
    check("new gui tools exposed", set(agent.GUI_TOOL_NAMES) <= names, sorted(agent.GUI_TOOL_NAMES - names))
    check("scroll schema present", "scroll" in names)
    check("drag schema present", "drag" in names)
    check("window_action schema present", "window_action" in names)
    check("screen info schema present", "get_screen_info" in names)
    check("wait schema present", "wait" in names)
    check("clipboard schema present", "clipboard" in names)
    check("ui tree schema present", "get_ui_tree" in names)
    check("ocr schema present", "read_screen_text" in names)
    view = next(item for item in agent.GUI_SCHEMAS if item["function"]["name"] == "view_screen")
    props = view["function"]["parameters"]["properties"]
    check("view_screen has window", "window" in props)
    check("view_screen has region", "region" in props)
    check("view_screen has ocr", "include_ocr" in props)
    check("view_screen no hidden save_path", "save_path" not in props)
finally:
    agent.gui_capabilities = saved_caps


# ---------- dispatch argument allow-list ----------
try:
    original_capture = agent.capture_gui
    agent.capture_gui = lambda *a, **k: None
    try:
        ws.dispatch("view_screen", {"save_path": os.path.join(base, "x.png")})
        check("dispatch rejects hidden save_path", False)
    except agent.ToolError as exc:
        check("dispatch rejects hidden save_path", "does not accept" in str(exc), str(exc))
finally:
    agent.capture_gui = original_capture


# ---------- move_mouse approval (P0) ----------
try:
    moves = []
    agent.gui_input_available = lambda: True
    agent.gui_move_mouse = lambda x, y, window=None: moves.append((x, y, window)) or "moved"
    ws_deny = agent.Workspace(root=base, confirm=True, allow_gui=True)
    ws_deny.approval_handler = lambda action, detail: False
    try:
        ws_deny.move_mouse(10, 20)
        check("move_mouse asks approval", False)
    except agent.ToolError as exc:
        check("move_mouse asks approval", "denied" in str(exc), str(exc))
    ws_allow = agent.Workspace(root=base, confirm=False, allow_gui=True)
    ws_allow.move_mouse(10, 20)
    check("move_mouse runs without confirm", moves == [(10, 20, None)], moves)
finally:
    agent.gui_move_mouse = getattr(agent, "_saved_move", agent.gui_move_mouse) if hasattr(agent, "_saved_move") else agent.gui_move_mouse
    # Restore a functional backend for the remaining tests.
    import importlib
    spec2 = importlib.util.spec_from_file_location("agent_gui_backends_reset", AGENT)
    reset = importlib.util.module_from_spec(spec2)
    sys.argv = ["benben-agent.py"]
    spec2.loader.exec_module(reset)
    agent.gui_move_mouse = reset.gui_move_mouse
    agent.gui_input_available = reset.gui_input_available


# ---------- window-relative click and new actions ----------
info = agent.WindowInfo("123", "42", "Demo", 100, 50, 400, 300, True, "demo", False)
calls = []
try:
    agent.gui_input_available = lambda: True
    agent.gui_window_available = lambda: True
    agent.gui_find_window = lambda target: info
    agent.gui_click = lambda x, y, button="left", count=1, window=None: calls.append(("click", x, y, button, count, window)) or "clicked"
    agent.gui_scroll = lambda direction, amount=3, x=None, y=None, window=None: calls.append(("scroll", direction, amount, window)) or "scrolled"
    agent.gui_drag = lambda x1, y1, x2, y2, button="left", duration_ms=300, window=None: calls.append(("drag", x1, y1, x2, y2, window)) or "dragged"
    agent.gui_window_action = lambda action, target, x=None, y=None, width=None, height=None: calls.append(("window_action", action, target)) or "acted"
    ws2 = agent.Workspace(root=base, confirm=False, allow_gui=True)
    ws2.click(10, 20, window="Demo")
    ws2.scroll("down", 4, window="Demo")
    ws2.drag(1, 2, 3, 4, window="Demo")
    ws2.window_action("close", "Demo")
    check("window click passes target", calls[0] == ("click", 10, 20, "left", 1, "123"), calls)
    check("scroll passes target", calls[1] == ("scroll", "down", 4, "123"), calls)
    check("drag passes target", calls[2] == ("drag", 1, 2, 3, 4, "123"), calls)
    check("window_action runs", calls[3] == ("window_action", "close", "123"), calls)
    try:
        ws2.click(999, 20, window="Demo")
        check("window-relative bounds checked", False)
    except agent.ToolError as exc:
        check("window-relative bounds checked", "outside window" in str(exc), str(exc))
finally:
    # Reload to restore all monkeypatched module functions.
    import importlib
    spec3 = importlib.util.spec_from_file_location("agent_gui_backends_reset2", AGENT)
    reset2 = importlib.util.module_from_spec(spec3)
    sys.argv = ["benben-agent.py"]
    spec3.loader.exec_module(reset2)
    agent.gui_input_available = reset2.gui_input_available
    agent.gui_window_available = reset2.gui_window_available
    agent.gui_find_window = reset2.gui_find_window
    agent.gui_click = reset2.gui_click
    agent.gui_scroll = reset2.gui_scroll
    agent.gui_drag = reset2.gui_drag
    agent.gui_window_action = reset2.gui_window_action


# ---------- sensitive window policy ----------
saved_settings = dict(agent.GUI_SETTINGS)
try:
    agent.GUI_SETTINGS["allow_sensitive"] = False
    agent.gui_capture_available = lambda: True
    agent.gui_list_windows = lambda: [agent.WindowInfo("9", "1", "Bank login", 0, 0, 300, 200, False, "bank", True)]
    ws3 = agent.Workspace(root=base, confirm=False, allow_gui=True)
    try:
        ws3.view_screen()
        check("sensitive capture refused", False)
    except agent.ToolError as exc:
        check("sensitive capture refused", "sensitive" in str(exc), str(exc))
finally:
    agent.GUI_SETTINGS.clear()
    agent.GUI_SETTINGS.update(saved_settings)
    import importlib
    spec4 = importlib.util.spec_from_file_location("agent_gui_backends_reset3", AGENT)
    reset3 = importlib.util.module_from_spec(spec4)
    sys.argv = ["benben-agent.py"]
    spec4.loader.exec_module(reset3)
    agent.gui_capture_available = reset3.gui_capture_available
    agent.gui_list_windows = reset3.gui_list_windows


# ---------- insensitive junk in the pattern list ----------
# str(None) is "None", which used to become a pattern that matches every window
# title containing "none" - so a config with a null entry made ordinary windows
# look sensitive.
try:
    agent.GUI_SETTINGS["sensitive_patterns"] = [None, "", "   ", 42, "password"]
    patterns = agent._sensitive_patterns()
    check(
        "junk entries are not turned into patterns",
        "none" not in patterns and "42" not in patterns,
        patterns,
    )
    check("a real pattern survives", "password" in patterns, patterns)
    check(
        "a title with 'None' is not sensitive",
        not agent._window_is_sensitive("someNoneWindow"),
        agent._sensitive_patterns(),
    )
    check(
        "a real sensitive title still matches",
        agent._window_is_sensitive("Password Manager"),
    )

    agent.GUI_SETTINGS["sensitive_patterns"] = [None, 42, ""]
    fallback = agent._sensitive_patterns()
    check(
        "all-junk list falls back to the built-in patterns",
        len(fallback) == len(agent.GUI_SENSITIVE_PATTERNS),
        len(fallback),
    )
    check("fallback still knows bank windows", agent._window_is_sensitive("招商银行"))

    errors4 = []
    normalized4 = agent._normalize_defaults(
        {"gui_sensitive_patterns": [None, "passwd", "  ", 7]}, errors4
    )
    check(
        "config normalisation drops junk patterns too",
        normalized4["gui_sensitive_patterns"] == ["passwd"],
        normalized4["gui_sensitive_patterns"],
    )
finally:
    agent.GUI_SETTINGS.clear()
    agent.GUI_SETTINGS.update(saved_settings)


# ---------- masking actually paints black ----------
# _mask_regions used to build a shell string; it now passes argv. Either way the
# pixels must change, otherwise a sensitive window is sent unmasked.
import subprocess as _subprocess

_converter = agent._image_converter()


def mean_gray(path):
    proc = _subprocess.run(
        [_converter[0], path, "-colorspace", "Gray", "-format", "%[fx:mean*255]", "info:"],
        capture_output=True,
        text=True,
    )
    try:
        return float(proc.stdout)
    except (TypeError, ValueError):
        return None


if _converter is None or _converter[0].endswith("sips"):
    print("skip  no ImageMagick for the masking check")
else:
    mask_path = os.path.join(base, "mask.png")
    made = _subprocess.run(
        [_converter[0], "-size", "120x80", "xc:white", mask_path],
        capture_output=True,
    )
    if made.returncode != 0:
        print("skip  could not create the masking fixture")
    else:
        before = mean_gray(mask_path)
        ok = agent._mask_regions(mask_path, [(0, 0, 60, 40)])
        after = mean_gray(mask_path)
        check("masking reports success", ok, ok)
        check(
            "masking darkens the image",
            before is not None and after is not None and after < before - 1,
            (before, after),
        )

        # A path with a space and a quote must not break the command.
        odd_path = os.path.join(base, "mask odd 'name'.png")
        _subprocess.run(
            [_converter[0], "-size", "60x40", "xc:white", odd_path],
            capture_output=True,
        )
        odd_before = mean_gray(odd_path)
        odd_ok = agent._mask_regions(odd_path, [(0, 0, 30, 20)])
        odd_after = mean_gray(odd_path)
        check(
            "masking survives an awkward path",
            odd_ok
            and odd_before is not None
            and odd_after is not None
            and odd_after < odd_before - 1,
            (odd_ok, odd_before, odd_after),
        )


# ---------- coordinate conversion printed with the capture ----------
# Click accuracy depends on the model knowing how image pixels map to screen
# pixels. A scaled capture, a window capture and a region capture all shift the
# origin, and the result text has to spell the mapping out.
try:
    from PIL import Image as _PILImage
except ImportError:
    _PILImage = None

conv_available = agent._image_converter() is not None


def _fake_capture(path, window=None, region=None):
    size = "1536x960"
    if region:
        size = f"{region[2]}x{region[3]}"
    elif window:
        size = "800x600"
    converter = agent._image_converter()
    if converter is None:
        # 没有可用的图像工具：这些像素级断言在当前平台上无法验证。
        return
    _subprocess.run([converter[0], "-size", size, "xc:white", path],
                    capture_output=True)


if agent._image_converter() is None:
    print("skip  coordinate conversion checks (no image tool)")
else:
    saved_capture_available = agent.gui_capture_available
    saved_list = agent.gui_list_windows
    saved_capture_gui = agent.capture_gui
    try:
        agent.gui_capture_available = lambda: True
        agent.gui_input_available = lambda: True
        agent.gui_list_windows = lambda: []
        agent.capture_gui = _fake_capture
        coord_ws = agent.Workspace(root=base, confirm=False, allow_gui=True)

        plain = coord_ws.view_screen(save_path=os.path.join(base, "c1.png"))
        check(
            "unscaled full screen needs no conversion",
            "coordinates:" not in plain.text,
            plain.text,
        )

        scaled = coord_ws.view_screen(save_path=os.path.join(base, "c2.png"), max_edge=768)
        check(
            "scaled capture prints a scale factor",
            "screen_x = round(image_x * 2) + 0" in scaled.text,
            scaled.text,
        )
        check(
            "scaled capture names both sizes",
            "this image is 768x480" in scaled.text and "1536x960" in scaled.text,
            scaled.text,
        )
        check(
            "scaled capture explains how to click",
            "pass screen_x/screen_y to click" in scaled.text,
            scaled.text,
        )

        agent.gui_list_windows = lambda: [
            agent.WindowInfo("123", "1", "Editor", 200, 150, 800, 600, True, "code", False)
        ]
        win_target = agent.WindowInfo("123", "1", "Editor", 200, 150, 800, 600, True, "code", False)
        saved_find = agent.gui_find_window
        agent.gui_find_window = lambda target: win_target
        try:
            win = coord_ws.view_screen(window="123")
        finally:
            agent.gui_find_window = saved_find
        check(
            "window capture prints the window offset",
            "at +200+150" in win.text and "image_x + 200" in win.text,
            win.text,
        )

        reg = coord_ws.view_screen(region=[100, 80, 400, 300])
        check(
            "region capture prints the region offset",
            "image_x + 100" in reg.text and "image_y + 80" in reg.text,
            reg.text,
        )

        if _PILImage is not None and conv_available:
            grid_path = os.path.join(base, "c3.png")
            coord_ws.view_screen(save_path=grid_path, grid=100)
            image = _PILImage.open(grid_path).convert("RGB")

            def is_red(px):
                return px[0] > 80 and px[1] < 80 and px[2] < 80

            check(
                "grid draws an edge tick at the step",
                is_red(image.getpixel((100, 3))),
                image.getpixel((100, 3)),
            )
            check(
                "grid draws a left-edge tick",
                is_red(image.getpixel((3, 500))),
                image.getpixel((3, 500)),
            )
            check(
                "grid keeps the middle of the shot clear",
                image.getpixel((500, 500)) == (255, 255, 255),
                image.getpixel((500, 500)),
            )
            check(
                "grid labels the ticks",
                any(is_red(image.getpixel((x, y))) for x in range(103, 125) for y in range(5, 14)),
                "no red pixels near the first top label",
            )

            # grid=0 must not draw anything over the capture.
            plain_grid_path = os.path.join(base, "c4.png")
            coord_ws.view_screen(save_path=plain_grid_path, grid=0)
            plain_image = _PILImage.open(plain_grid_path).convert("RGB")
            check(
                "grid=0 draws no grid",
                not is_red(plain_image.getpixel((100, 3)))
                and plain_image.getpixel((500, 500)) == (255, 255, 255),
                plain_image.getpixel((100, 3)),
            )
        else:
            print("skip  no PIL/ImageMagick for the grid pixel checks")
    finally:
        agent.gui_capture_available = saved_capture_available
        agent.gui_list_windows = saved_list
        agent.capture_gui = saved_capture_gui


# ---------- click accepts the coordinates of the capture ----------
# view_screen prints a conversion; passing the same window=/region= to click
# removes the arithmetic entirely, which is where click accuracy was lost.
saved_input_available = agent.gui_input_available
saved_gui_click = agent.gui_click
saved_gui_move = agent.gui_move_mouse
saved_gui_drag = agent.gui_drag
saved_gui_scroll = agent.gui_scroll
saved_find2 = agent.gui_find_window
clicked = []
try:
    agent.gui_input_available = lambda: True
    agent.gui_click = lambda x, y, b, c, w: clicked.append((x, y, b, c, w)) or f"click {x},{y}"
    agent.gui_move_mouse = lambda x, y, w: clicked.append(("move", x, y)) or "moved"
    agent.gui_drag = lambda x1, y1, x2, y2, b, dur, w: clicked.append(
        ("drag", x1, y1, x2, y2)
    ) or "dragged"
    agent.gui_scroll = lambda d, a, x, y, w: clicked.append(("scroll", d, x, y)) or "scrolled"
    agent.gui_find_window = lambda t: agent.WindowInfo(
        "1", "1", "W", 0, 0, 4000, 4000, True, "app", False
    )
    click_ws = agent.Workspace(root=base, confirm=False, allow_gui=True)

    click_ws.click(100, 200)
    check(
        "bare click stays absolute",
        clicked[-1][:2] == (100, 200),
        clicked[-1],
    )

    clicked.clear()
    click_ws.click(50, 60, region=[300, 150, 400, 300])
    check(
        "region click is offset to the screen",
        clicked[-1][:2] == (350, 210),
        clicked[-1],
    )

    # A point inside the region must land inside it on screen, and the offset
    # must be the region origin, not the region centre.
    click_ws.click(0, 0, region=[300, 150, 400, 300])
    check("region origin maps to the region corner", clicked[-1][:2] == (300, 150), clicked[-1])

    try:
        click_ws.click(400, 10, region=[300, 150, 400, 300])
        check("click outside a region is refused", False)
    except agent.ToolError as exc:
        check(
            "click outside a region is refused",
            "outside region" in str(exc),
            str(exc),
        )

    try:
        click_ws.click(10, 10, window="1", region=[0, 0, 100, 100])
        check("window and region are exclusive", False)
    except agent.ToolError as exc:
        check("window and region are exclusive", "not both" in str(exc), str(exc))

    clicked.clear()
    click_ws.move_mouse(5, 7, region=[100, 200, 300, 300])
    check("region move is offset", clicked[-1] == ("move", 105, 207), clicked[-1])

    clicked.clear()
    click_ws.drag(10, 20, 110, 120, region=[500, 400, 400, 300])
    check(
        "region drag offsets both ends",
        clicked[-1] == ("drag", 510, 420, 610, 520),
        clicked[-1],
    )

    clicked.clear()
    click_ws.scroll("down", 3, region=[200, 100, 400, 200])
    check(
        "region scroll targets the centre",
        clicked[-1] == ("scroll", "down", 400, 200),
        clicked[-1],
    )
finally:
    agent.gui_input_available = saved_input_available
    agent.gui_click = saved_gui_click
    agent.gui_move_mouse = saved_gui_move
    agent.gui_drag = saved_gui_drag
    agent.gui_scroll = saved_gui_scroll
    agent.gui_find_window = saved_find2


# ---------- clipboard approval ----------
try:
    written = []
    agent.gui_input_available = lambda: True
    agent.gui_clipboard_write = lambda text: written.append(text)
    ws_deny = agent.Workspace(root=base, confirm=True, allow_gui=True)
    ws_deny.approval_handler = lambda action, detail: False
    try:
        ws_deny.clipboard("write", "secret")
        check("clipboard write asks approval", False)
    except agent.ToolError as exc:
        check("clipboard write asks approval", "denied" in str(exc), str(exc))
    ws_allow = agent.Workspace(root=base, confirm=False, allow_gui=True)
    ws_allow.clipboard("write", "hello")
    check("clipboard write runs", written == ["hello"], written)
finally:
    import importlib
    spec5 = importlib.util.spec_from_file_location("agent_gui_backends_reset4", AGENT)
    reset4 = importlib.util.module_from_spec(spec5)
    sys.argv = ["benben-agent.py"]
    spec5.loader.exec_module(reset4)
    agent.gui_clipboard_write = reset4.gui_clipboard_write
    agent.gui_input_available = reset4.gui_input_available


# ---------- screenshot retention ----------
saved_dir = agent.SCREENSHOT_DIR
try:
    shot_dir = tempfile.mkdtemp(prefix="gui-shots-")
    agent.SCREENSHOT_DIR = shot_dir
    agent.GUI_SETTINGS["screenshot_days"] = 1
    agent.GUI_SETTINGS["screenshot_max"] = 2
    old = os.path.join(shot_dir, "old.png")
    with open(old, "wb") as handle:
        handle.write(b"x")
    os.utime(old, (time.time() - 3 * 86400, time.time() - 3 * 86400))
    for index in range(4):
        path = os.path.join(shot_dir, f"new{index}.png")
        with open(path, "wb") as handle:
            handle.write(b"x")
        os.utime(path, (time.time() - index, time.time() - index))
    removed = agent.cleanup_screenshots()
    left = sorted(os.listdir(shot_dir))
    check("old screenshots removed", not os.path.exists(old), left)
    check("screenshot count capped", len(left) == 2, left)
    check("cleanup returns count", removed == 3, removed)
finally:
    agent.SCREENSHOT_DIR = saved_dir
    agent.GUI_SETTINGS["screenshot_days"] = saved_settings.get("screenshot_days", 7)
    agent.GUI_SETTINGS["screenshot_max"] = saved_settings.get("screenshot_max", 200)


# ---------- X11 command construction ----------
import importlib
spec_direct = importlib.util.spec_from_file_location("agent_gui_direct", AGENT)
direct = importlib.util.module_from_spec(spec_direct)
sys.argv = ["benben-agent.py"]
spec_direct.loader.exec_module(direct)
commands = []
direct.detect_gui_backend_name = lambda: "x11"
direct._xdotool = lambda *args, **kwargs: commands.append(args) or ""
direct.gui_scroll("down", 3)
check("x11 scroll uses wheel button", any("5" in item for item in commands), commands)
commands.clear()
direct.gui_drag(1, 2, 30, 40, duration_ms=20)
check("x11 drag presses and releases", any(item[0] == "mousedown" for item in commands) and any(item[0] == "mouseup" for item in commands), commands)
commands.clear()
win = direct.WindowInfo("77", "1", "Demo", 10, 20, 300, 200, False, "demo", False)
direct.gui_find_window = lambda target: win
direct.gui_click(5, 6, "left", 2, "77")
check("x11 window click uses window offset", any(item[:2] == ("mousemove", "--sync") and "--window" in item for item in commands), commands)

# ---------- OCR text search and click ----------
import importlib
spec_ocr = importlib.util.spec_from_file_location("agent_gui_ocr", AGENT)
ocr = importlib.util.module_from_spec(spec_ocr)
sys.argv = ["benben-agent.py"]
spec_ocr.loader.exec_module(ocr)

# TSV parser: one line made of two words.
tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
tsv += "5\t1\t1\t1\t1\t1\t10\t20\t30\t12\t90.0\tSave\n"
tsv += "5\t1\t1\t1\t1\t2\t45\t20\t35\t12\t88.0\tFile\n"
saved_run = ocr._run_gui_process
saved_which_func = ocr.shutil.which
try:
    ocr.shutil.which = lambda name: "/usr/bin/tesseract" if name == "tesseract" else saved_which_func(name)
    ocr._run_gui_process = lambda *a, **k: ocr.subprocess.CompletedProcess(
        a[0] if a else [], 0, tsv.encode(), b""
    )
    lines = ocr._ocr_lines("fake.png", "eng")
    check("ocr groups words into a line", len(lines) == 1, lines)
    check("ocr joins line text", lines and lines[0]["text"] == "Save File", lines)
    check("ocr box spans both words", lines and lines[0]["width"] >= 70, lines)
finally:
    ocr._run_gui_process = saved_run
    ocr.shutil.which = saved_which_func

try:
    win = ocr.WindowInfo("55", "1", "Editor", 100, 200, 500, 300, False, "app", False)
    match = {
        "text": "Save File", "x": 110, "y": 220, "width": 80, "height": 20,
        "center_x": 150, "center_y": 230, "confidence": 90.0,
    }
    ocr.gui_capture_available = lambda: True
    ocr.gui_ocr_available = lambda: True
    ocr.gui_input_available = lambda: True
    ocr.gui_window_available = lambda: True
    ocr.gui_find_window = lambda target: win
    ocr.gui_find_text = lambda *a, **k: [dict(match)]
    ocr.gui_list_windows = lambda: [win]
    ws_ocr = ocr.Workspace(root=base, confirm=False, allow_gui=True)
    text = ws_ocr.find_text("Save", window="Editor")
    check("find_text reports match", "Save File" in text and "center=(150, 230)" in text, text)
    clicked = []
    ocr.gui_click = lambda x, y, button="left", count=1, window=None: clicked.append((x, y, button, count, window)) or "clicked"
    result = ws_ocr.click_text("Save", window="Editor")
    check("click_text clicks relative center", clicked == [(50, 30, "left", 1, "55")], clicked)
    check("click_text reports result", "clicked 'Save'" in result, result)
finally:
    pass

# Stable-screen wait: two identical captures should settle immediately.
spec_wait = importlib.util.spec_from_file_location("agent_gui_wait", AGENT)
wait_mod = importlib.util.module_from_spec(spec_wait)
sys.argv = ["benben-agent.py"]
spec_wait.loader.exec_module(wait_mod)
saved_capture_gui = wait_mod.capture_gui
try:
    def fake_capture(path, **kwargs):
        with open(path, "wb") as handle:
            handle.write(b"stable")
    wait_mod.capture_gui = fake_capture
    started = time.monotonic()
    message = wait_mod.gui_wait_stable(stable_ms=100, timeout=2)
    check("stable wait returns", "stable" in message, message)
    check("stable wait is bounded", time.monotonic() - started < 2.0)
finally:
    wait_mod.capture_gui = saved_capture_gui


# ---------- config defaults ----------
defaults = agent.default_settings()
check("gui defaults max edge", defaults["gui_max_edge"] == agent.SCREENSHOT_MAX_EDGE)
check("gui defaults png", defaults["gui_image_format"] == "png")
check("gui defaults mask sensitive", defaults["gui_mask_sensitive"] is True)
normalized = agent._normalize_defaults({
    "gui_max_edge": 1280,
    "gui_image_format": "jpeg",
    "gui_allow_sensitive": True,
    "gui_screenshot_days": 3,
    "gui_ocr_lang": "chi_sim+eng",
})
check("gui config max edge", normalized["gui_max_edge"] == 1280)
check("gui config format", normalized["gui_image_format"] == "jpeg")
check("gui config sensitive", normalized["gui_allow_sensitive"] is True)
check("gui config days", normalized["gui_screenshot_days"] == 3)
check("gui config ocr lang", normalized["gui_ocr_lang"] == "chi_sim+eng")

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all gui backend checks passed")
