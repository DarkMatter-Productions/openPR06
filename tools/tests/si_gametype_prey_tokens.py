#!/usr/bin/env python3
"""openPR06: the engine writes only si_gameType values Prey's game accepts.

Prey's si_gameType takes singleplayer, deathmatch and Team DM
(si_gameTypeArgs in src/game/gamesys/SysCvar.cpp). The engine's listen-server,
connect, reconnect and light-grid bake paths came from Quake 4 and wrote "DM".
That is not in Prey's list, so the cvar stored its first entry instead: a
listen server started as singleplayer, loaded the single-player menus and read
the weapon wheel after the level load (issue #69, PR #72). The writers name
OPENPR06_SI_GAMETYPE_DEATHMATCH, and the cvar system keeps no per-cvar alias.

Common.cpp's Quake 4 game-type table and its normalisation only act on a
game_mp module, which openPR06 never selects; this test pins that too.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

WRITERS = (
    "src/framework/async/AsyncNetwork.cpp",
    "src/framework/Session.cpp",
    "src/framework/Session_menu.cpp",
)


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")


def main() -> int:
    failures = []

    syscvar = read("src/game/gamesys/SysCvar.cpp")
    m = re.search(r"^const char \*si_gameTypeArgs\[\]\s*=\s*\{([^}]*)\};", syscvar, re.M)
    if not m:
        print("FAILED: SysCvar.cpp has no si_gameTypeArgs list")
        return 1
    accepted = re.findall(r'"([^"]+)"', m.group(1))

    licensee = read("src/framework/licensee.h")
    m = re.search(r'#define OPENPR06_SI_GAMETYPE_DEATHMATCH\s+"([^"]+)"', licensee)
    if not m:
        failures.append("licensee.h does not define OPENPR06_SI_GAMETYPE_DEATHMATCH")
    elif m.group(1) not in accepted:
        failures.append(f"OPENPR06_SI_GAMETYPE_DEATHMATCH is {m.group(1)!r}, not one of {accepted}")

    literal = re.compile(r'SetCVarString\(\s*"si_gameType"\s*,\s*"([^"]*)"\s*\)')
    uses = 0
    for path in WRITERS:
        source = read(path)
        for value in literal.findall(source):
            if value not in accepted:
                failures.append(f"{path} writes si_gameType {value!r}, which Prey's list {accepted} lacks")
        uses += source.count('SetCVarString( "si_gameType", OPENPR06_SI_GAMETYPE_DEATHMATCH )')
    if uses < 6:
        failures.append(f"expected the listen, connect, reconnect and bake paths to write OPENPR06_SI_GAMETYPE_DEATHMATCH (6 sites), found {uses}")

    cvars = read("src/framework/CVarSystem.cpp")
    if '"si_gameType"' in cvars:
        failures.append("CVarSystem.cpp special-cases si_gameType; fix the writer instead")

    common = read("src/framework/Common.cpp")
    m = re.search(r"static const char \*openPR06_SelectGameModuleBaseName\( void \) \{(.*?)\n\}", common, re.S)
    if not m or 'return "game";' not in m.group(1) or "game_mp" in m.group(1):
        failures.append("openPR06_SelectGameModuleBaseName no longer always selects the unified 'game' module, "
                        "so Common.cpp's Quake 4 'DM' normalisation could run")

    for failure in failures:
        print("FAILED:", failure)
    print("si_gametype_prey_tokens:", "ok" if not failures else f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
