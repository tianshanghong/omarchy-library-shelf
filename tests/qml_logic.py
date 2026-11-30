#!/usr/bin/env python3
"""Offscreen Quickshell QML logic and UI-safety checks for wwang.library-shelf."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
SHELL = Path(os.environ.get("OMARCHY_SHELL", "/usr/share/omarchy/shell"))

if shutil.which("quickshell") is None:
    raise SystemExit("quickshell is not installed; QML checks cannot run")
if not SHELL.is_dir():
    raise SystemExit(f"Omarchy shell modules not found at {SHELL}")

# Static check: plugin QML must never use bare Text { without textFormat: Text.PlainText
# and QML/JS must never contain Python-style \U000xxxxx escapes (which QML strips).
for qml_file in ROOT.glob("*.qml"):
    content = qml_file.read_text(encoding="utf-8")
    if re.search(r"\\U[0-9a-fA-F]{4,8}", content):
        raise AssertionError(f"Unsupported \\U escape in {qml_file.name}")
    for m in re.finditer(r"\bText\s*\{", content):
        snippet = content[m.start() : m.start() + 240]
        if "textFormat: Text.PlainText" not in snippet:
            raise AssertionError(f"Unsafe bare Text element in {qml_file.name}: {snippet[:80]}")

for js_file in ROOT.glob("*.js"):
    if re.search(r"\\U[0-9a-fA-F]{4,8}", js_file.read_text(encoding="utf-8")):
        raise AssertionError(f"Unsupported \\U escape in {js_file.name}")

# Static i18n integrity check: every key must match between catalogs and QML/JS usage
en_catalog = json.loads((ROOT / "i18n/en.json").read_text(encoding="utf-8"))
zh_catalog = json.loads((ROOT / "i18n/zh-CN.json").read_text(encoding="utf-8"))
i18n_keys = set()
for code_file in (ROOT / "Panel.qml", ROOT / "Model.js"):
    code_txt = code_file.read_text(encoding="utf-8")
    for m in re.finditer(r'strings\.tn?\(\s*"([^"]+)"', code_txt):
        i18n_keys.add(m.group(1))
for key in sorted(i18n_keys):
    assert key in en_catalog, f"Missing i18n key '{key}' in i18n/en.json"
    assert key in zh_catalog, f"Missing i18n key '{key}' in i18n/zh-CN.json"
unused_en = sorted(set(en_catalog) - i18n_keys)
unused_zh = sorted(set(zh_catalog) - i18n_keys)
assert not unused_en, f"Unused i18n keys in i18n/en.json: {unused_en}"
assert not unused_zh, f"Unused i18n keys in i18n/zh-CN.json: {unused_zh}"

# Marketplace hygiene: plugin source and test fixtures must not embed local home paths or secrets
source_files = (
    [ROOT / "manifest.json", ROOT / "README.md"]
    + list(ROOT.glob("*.qml"))
    + list(ROOT.glob("*.js"))
    + list((ROOT / "i18n").glob("*.json"))
    + list((ROOT / "backend").glob("*.py"))
    + list((ROOT / "tests").glob("test_*.py"))
    + list((ROOT / "tests/qml").glob("*.qml"))
)
forbidden_patterns = [
    ("local home path", re.compile(r"/home/[A-Za-z0-9._-]+")),
    ("embedded secret/token", re.compile(r"(ghp_|gho_|github_pat_|AKIA[0-9A-Z]{16}|BEGIN [A-Z ]*PRIVATE KEY)")),
]
for src in source_files:
    txt = src.read_text(encoding="utf-8")
    for label, pattern in forbidden_patterns:
        if pattern.search(txt):
            raise AssertionError(f"{label} found in {src.relative_to(ROOT)}")

env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
env.pop("WAYLAND_DISPLAY", None)
env.pop("DISPLAY", None)
env.pop("QT_QPA_PLATFORMTHEME", None)

with tempfile.TemporaryDirectory(prefix="library-shelf-qml-") as directory:
    harness = Path(directory)
    shutil.copy(ROOT / "tests/qml/shell.qml", harness / "shell.qml")
    for name in ("Service.qml", "Model.js", "PlainText.qml"):
        shutil.copy(ROOT / name, harness / name)
    shutil.copy(ROOT / "Panel.qml", harness / "BarPanel.qml")
    shutil.copytree(ROOT / "i18n", harness / "i18n")
    shutil.copytree(ROOT / "backend", harness / "backend")
    (harness / "Commons").symlink_to(SHELL / "Commons")
    shutil.copytree(SHELL / "Ui", harness / "Ui", symlinks=True)
    shutil.copy(ROOT / "tests/qml/KeyboardPanel.qml", harness / "Ui/KeyboardPanel.qml")

    runtime = harness / "runtime"
    runtime.mkdir(mode=0o700)
    env["XDG_RUNTIME_DIR"] = str(runtime)
    env["XDG_DATA_HOME"] = str(harness / "xdg_data")

    shell = subprocess.Popen(
        ["quickshell", "-p", str(harness)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    timer = threading.Timer(30, shell.kill)
    timer.start()
    lines = []
    for line in shell.stdout:
        lines.append(line)
        if re.search(r"qml:\s+(ALL OK|\d+ FAILED)", re.sub(r"\x1b\[[0-9;]*m", "", line)):
            break
    timer.cancel()
    shell.kill()
    shell.wait()
    output = "".join(lines)

plain = re.sub(r"\x1b\[[0-9;]*m", "", output)
for bad in ("TypeError", "ReferenceError", "Unable to assign", "Binding loop"):
    assert bad not in plain, f"QML runtime error/warning '{bad}' detected:\n{plain[-2000:]}"

checks = re.findall(r"qml:\s+(ok|FAIL)\s+(.*?)\s*$", plain, re.MULTILINE)
failed = [name for state, name in checks if state == "FAIL"]

assert checks, "the harness produced no checks:\n" + plain[-2000:]
assert not failed, "failed: " + "; ".join(failed)
assert "ALL OK" in plain, "harness did not finish:\n" + plain[-2000:]

print(f'{{"qml_logic_checks": {len(checks)}, "i18n_keys": {len(i18n_keys)}, "failed": 0}}')
