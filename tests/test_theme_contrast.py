"""Theme token contrast and dark-theme consistency."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
text = (ROOT / "benben-agent.py").read_text(encoding="utf-8")
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def rgb(value):
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(char * 2 for char in value)
    if len(value) != 6:
        return None
    return tuple(int(value[index:index + 2], 16) / 255 for index in (0, 2, 4))


def luminance(color):
    def channel(value):
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(item) for item in color)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first, second):
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


base_match = re.search(r"<style>:root\s*\{(.*?)\n\}", text, re.S)
base = {
    key: value.strip()
    for key, value in re.findall(r"--([\w-]+):\s*([^;]+);", base_match.group(1))
} if base_match else {}
blocks = {"light": base}
for match in re.finditer(r':root\[data-theme="([^"]+)"\]\s*\{(.*?)\n\}', text, re.S):
    blocks[match.group(1)] = {
        key: value.strip()
        for key, value in re.findall(r"--([\w-]+):\s*([^;]+);", match.group(2))
    }

check("theme blocks found", len(blocks) >= 10, sorted(blocks))
check("only one manual dark block", text.count(':root[data-theme="dark"]') == 1,
      text.count(':root[data-theme="dark"]'))
# 基础 :root 块（没设 data-theme 时的默认浅色）以前没查，一并纳入。
blocks["base"] = base

for name, values in blocks.items():
    bg = rgb(values.get("bg", ""))
    surface = rgb(values.get("surface", ""))
    surface2 = rgb(values.get("surface-2", ""))
    if bg is None or surface is None:
        continue
    surfaces = [("bg", bg), ("surface", surface)] + ([("surface-2", surface2)] if surface2 else [])
    # text-faint 现在是「元信息」级（时间戳/ID/分支标签），要看得清；
    # 占位符与禁用态走 --text-hint（故意淡，不查对比度）。
    required = ("text-muted", "text-dim", "text-faint", "accent-strong")
    for key in required:
        color = rgb(values.get(key, ""))
        if color is None:
            check(f"{name}: {key} exists", False, values)
            continue
        for bg_name, bg_color in surfaces:
            check(f"{name}: {key} on {bg_name}", contrast(color, bg_color) >= 4.5,
                  f"{values.get(key)} {contrast(color, bg_color):.2f}")
    check(f"{name}: text-hint exists", rgb(values.get("text-hint", "")) is not None, values)
    for key in ("ok", "ok-2", "warn", "danger"):
        color = rgb(values.get(key, ""))
        if color is None:
            continue
        for bg_name, bg_color in surfaces[1:]:
            check(f"{name}: {key} readable on {bg_name}", contrast(color, bg_color) >= 4.5,
                  f"{values.get(key)} {contrast(color, bg_color):.2f}")

manual_dark = blocks.get("dark", {})
auto = re.search(
    r'@media \(prefers-color-scheme: dark\) \{\s*'
    r':root:not\(\[data-theme="light"\]\):not\(\[data-theme="dark"\]\) \{(.*?)\n  \}',
    text,
    re.S,
)
auto_dark = {
    key: value.strip()
    for key, value in re.findall(r"--([\w-]+):\s*([^;]+);", auto.group(1))
} if auto else {}
check("auto dark block found", bool(auto_dark))
check("auto dark matches manual dark", auto_dark == manual_dark,
      {key: (manual_dark.get(key), auto_dark.get(key))
       for key in manual_dark if auto_dark.get(key) != manual_dark[key]})

catalog = re.search(r"const THEME_CATALOG = \[(.*?)\n\];", text, re.S)
catalog_body = catalog.group(1) if catalog else ""
catalog_ids = set(re.findall(r'id: "([^"]+)"', catalog_body))
theme_names = ("light", "sand", "ocean", "rose", "forest", "slate", "paper", "lilac",
               "dark", "midnight", "everglade", "plum", "ember", "graphite", "tokyo", "wine")
for name in theme_names:
    check(f"catalog lists {name}", name in catalog_ids, sorted(catalog_ids))
# 色卡不再手写 hex：以前手写的 dim/ok/warn/danger 和 CSS 实际值已经对不上。
# 预览改成从 stylesheet 读真实变量（themePreviewColors）。
check("catalog has no hardcoded hex", not re.search(r"#[0-9a-fA-F]{6}", catalog_body), catalog_body[:300])
check("theme preview reads CSS variables", "function themePreviewColors" in text
      and 'getPropertyValue' in text, "themePreviewColors")
check("themeCard uses CSS-derived colors", "themePreviewColors(item.id)" in text)
check("accent-bg text rules use accent-on-bg",
      not re.search(r'background:\s*var\(--accent-bg\)[^{}]*?(?<![-a-z])color:\s*var\(--accent(-strong)?\)', text),
      "found rule with accent text on accent-bg background")
check("scrollbar follows theme", "scrollbar-color: var(" in text)

# 新令牌 --accent-on-bg：压在 --accent-bg / --accent-bg-3 底色上的文字色。
# 以前这些规则直接用 --accent / --accent-strong，深色主题只有 2.5–4.3:1。
for name, values in blocks.items():
    if rgb(values.get("bg", "")) is None:
        continue
    color = rgb(values.get("accent-on-bg", ""))
    check(f"{name}: accent-on-bg exists", color is not None, values.get("accent-on-bg"))
    if color is None:
        continue
    for key in ("accent-bg", "accent-bg-3"):
        backdrop = rgb(values.get(key, ""))
        if backdrop is None:
            continue
        check(f"{name}: accent-on-bg on {key}", contrast(color, backdrop) >= 4.5,
              f"{values.get('accent-on-bg')} {contrast(color, backdrop):.2f}")
    # accent-strong 还会压到计划卡/Goal 停靠的 accent-bg-3。
    strong = rgb(values.get("accent-strong", ""))
    backdrop = rgb(values.get("accent-bg-3", ""))
    if strong is not None and backdrop is not None:
        check(f"{name}: accent-strong on accent-bg-3", contrast(strong, backdrop) >= 4.5,
              f"{values.get('accent-strong')} {contrast(strong, backdrop):.2f}")
    # 思考块文字（--thinking）是 11-12px，要能在三层面板上读。
    thinking = rgb(values.get("thinking", ""))
    if thinking is not None:
        for bg_name in ("bg", "surface", "surface-2"):
            backdrop = rgb(values.get(bg_name, ""))
            if backdrop is None:
                continue
            check(f"{name}: thinking on {bg_name}", contrast(thinking, backdrop) >= 4.5,
                  f"{values.get('thinking')} {contrast(thinking, backdrop):.2f}")
    # 占位符/提示（--text-hint）也是实际要读的小字，要求 4.5（以前是「故意淡，不查」）。
    hint = rgb(values.get("text-hint", ""))
    if hint is not None:
        for bg_name in ("bg", "surface"):
            backdrop = rgb(values.get(bg_name, ""))
            if backdrop is None:
                continue
            check(f"{name}: text-hint on {bg_name}", contrast(hint, backdrop) >= 4.5,
                  f"{values.get('text-hint')} {contrast(hint, backdrop):.2f}")

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all theme contrast checks passed")
