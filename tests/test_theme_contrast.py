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
catalog_rows = {}
if catalog:
    for row in re.findall(r"\{ id: \"([^\"]+)\".*?dim: \"([^\"]+)\"", catalog.group(1)):
        catalog_rows[row[0]] = row[1]
for name in ("light", "sand", "ocean", "rose", "forest", "slate", "paper", "lilac",
             "dark", "midnight", "everglade", "plum", "ember", "graphite", "tokyo", "wine"):
    check(f"catalog dim matches {name}",
          name in catalog_rows and catalog_rows[name] == blocks.get(name, {}).get("text-muted"),
          (catalog_rows.get(name), blocks.get(name, {}).get("text-muted")))

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all theme contrast checks passed")
