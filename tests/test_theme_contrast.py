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

for name, values in blocks.items():
    bg = rgb(values.get("bg", ""))
    surface = rgb(values.get("surface", ""))
    if bg is None or surface is None:
        continue
    required = ("text-muted", "text-dim", "text-faint-2", "accent-strong")
    for key in required:
        color = rgb(values.get(key, ""))
        if color is None:
            check(f"{name}: {key} exists", False, values)
            continue
        check(f"{name}: {key} on bg", contrast(color, bg) >= 4.5,
              f"{values.get(key)} {contrast(color, bg):.2f}")
        check(f"{name}: {key} on surface", contrast(color, surface) >= 4.5,
              f"{values.get(key)} {contrast(color, surface):.2f}")
    for key in ("ok", "ok-2", "warn", "danger"):
        color = rgb(values.get(key, ""))
        if color is None:
            continue
        check(f"{name}: {key} readable", contrast(color, surface) >= 4.5,
              f"{values.get(key)} {contrast(color, surface):.2f}")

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
