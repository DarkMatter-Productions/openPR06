#!/usr/bin/env python3
"""openPR06: the pointer's pictures do not outlive an engine reload.

src/ui/PointerCursor.cpp keeps up to four pointer pictures, each an image and
the idMaterial drawing it, keyed by the renderer's video restart count. An
engine reload (reloadEngine, as LOAD MOD issues) shuts the renderer and the
decl manager down and starts them again in the same renderer module, and
idRenderSystemLocal::Clear() sets videoRestartCount back to 0. A picture kept
from before the reload then matched again and drew its material, which the
decl manager had freed: the first menu frame after loading a mod from the
Mods page crashed in idGuiModel::DrawStretchPic (EnsureNotPurged). A mod whose
decls changed the allocation order crashed every time; others reused the
freed address by chance.

The interfaces' shutdown, which runs before the renderer's and the decls',
now forgets the pictures (UI_ShutdownPointerCursor).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")


def body(source: str, signature: str) -> str | None:
    start = source.find(signature)
    if start < 0:
        return None
    open_brace = source.find("{", start)
    depth = 0
    for i in range(open_brace, len(source)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return source[open_brace:i + 1]
    return None


def main() -> int:
    failures = []

    header = read("src/ui/PointerCursor.h")
    if "void UI_ShutdownPointerCursor();" not in header:
        failures.append("PointerCursor.h does not declare UI_ShutdownPointerCursor")

    cursor = read("src/ui/PointerCursor.cpp")
    reset = body(cursor, "void UI_ShutdownPointerCursor() {")
    if reset is None or not re.search(r"for\s*\(\s*PointerPicture&\s*picture\s*:\s*pictures\s*\)", reset):
        failures.append("UI_ShutdownPointerCursor does not clear every pointer picture")
    if cursor.count("void UI_ShutdownPointerCursor()") != 2:
        failures.append("UI_ShutdownPointerCursor needs a definition and an ID_DEDICATED stub")

    ui = read("src/ui/UserInterface.cpp")
    shutdown = body(ui, "void idUserInterfaceManagerLocal::Shutdown()")
    if shutdown is None or "UI_ShutdownPointerCursor();" not in shutdown:
        failures.append("idUserInterfaceManagerLocal::Shutdown does not call UI_ShutdownPointerCursor")

    common = read("src/framework/Common.cpp")
    teardown = body(common, "void idCommonLocal::ShutdownGame( bool reloading )")
    if teardown is None:
        failures.append("Common.cpp has no idCommonLocal::ShutdownGame")
    else:
        order = [teardown.find(call) for call in
                 ("uiManager->Shutdown()", "renderSystem->Shutdown()", "declManager->Shutdown()")]
        if min(order) < 0 or order != sorted(order):
            failures.append("ShutdownGame no longer shuts the interfaces down before the renderer and the decls")

    if failures:
        for failure in failures:
            print(f"FAILED: {failure}")
        return 1
    print("pointer_cursor_reload: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
