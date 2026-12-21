#!/usr/bin/env python3
"""Verify Hunter rifle and auto-cannon shot accent layering assets, shader, and game wiring."""
from __future__ import annotations

from pathlib import Path
import re
import sys
import wave
import struct
import math

ROOT = Path(__file__).resolve().parents[2]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8", errors="replace")


def parse_sndshd_blocks(text: str) -> dict[str, str]:
    cleaned = re.sub(r"//[^\n]*", "", text)
    blocks: dict[str, str] = {}
    for match in re.finditer(r"([A-Za-z0-9_./-]+)\s*\{([^}]*)\}", cleaned):
        blocks[match.group(1)] = match.group(2)
    return blocks


def main() -> int:
    failures: list[str] = []

    def require(condition: bool, message: str) -> None:
        if not condition:
            failures.append(message)

    pak0 = ROOT / "content" / "basepr" / "pak0"
    sndshd_path = pak0 / "sound" / "openpr06_weapon_variety.sndshd"
    require(sndshd_path.is_file(), f"missing {sndshd_path}")
    if not sndshd_path.is_file():
        print("FAIL:", failures[-1])
        return 1

    blocks = parse_sndshd_blocks(sndshd_path.read_text(encoding="utf-8"))
    expected = {
        "openpr06_rifle_fire_accent": ("5", "40", True),
        "openpr06_rifle_sniper_accent": ("5", "40", True),
        "openpr06_hunter_rifle_accent": ("1", "44", False),
        "openpr06_hunter_sniper_accent": ("1", "2000", False),
        "openpr06_autocannon_fire_accent": ("3", "20", True),
        "openpr06_autocannon_altfire_accent": ("3", "20", True),
    }

    seen_wavs: set[str] = set()
    for name, (min_d, max_d, omni_close) in expected.items():
        require(name in blocks, f"missing sound shader {name}")
        if name not in blocks:
            continue
        body = blocks[name]
        require(re.search(rf"\bmindistance\s+{re.escape(min_d)}\b", body) is not None,
                f"{name} must match retail mindistance {min_d}")
        require(re.search(rf"\bmaxdistance\s+{re.escape(max_d)}\b", body) is not None,
                f"{name} must match retail maxdistance {max_d}")
        require(re.search(r"\bno_dups\b", body) is not None, f"{name} must enable no_dups")
        if omni_close:
            require(re.search(r"\bomniwhenclose\b", body) is not None,
                    f"{name} must keep omniwhenclose")
        wavs = re.findall(r"sound/[A-Za-z0-9_./-]+\.wav", body)
        require(len(wavs) >= 6, f"{name} must list at least 6 accent WAVs (found {len(wavs)})")
        require(len(set(wavs)) == len(wavs), f"{name} must not list duplicate WAV paths")
        seen_wavs.update(wavs)

    for rel in sorted(seen_wavs):
        wav_path = pak0 / rel
        require(wav_path.is_file(), f"missing referenced WAV {rel}")
        if not wav_path.is_file():
            continue
        with wave.open(str(wav_path), "rb") as w:
            ch = w.getnchannels()
            sw = w.getsampwidth()
            sr = w.getframerate()
            n = w.getnframes()
            raw = w.readframes(n)
        require(ch == 1, f"{rel}: expected mono WAV, got {ch} channels")
        require(sw == 2, f"{rel}: expected 16-bit PCM WAV, got {sw * 8}-bit")
        require(sr in (22050, 44100), f"{rel}: unexpected sample rate {sr}")
        dur = n / float(sr)
        require(0.15 <= dur <= 1.25, f"{rel}: unexpected duration {dur:.3f}s")
        samples = struct.unpack("<" + "h" * n, raw)
        rms = math.sqrt(sum((s / 32768.0) ** 2 for s in samples) / max(1, n))
        require(rms > 0.02, f"{rel}: sample is unexpectedly silent (rms={rms:.5f})")

    entity_cpp = read("src/game/Entity.cpp")
    game_local_cpp = read("src/game/Game_local.cpp")
    syscvar_cpp = read("src/game/gamesys/SysCvar.cpp")
    syscvar_h = read("src/game/gamesys/SysCvar.h")

    for retail, accent in (
        ("weapon_rifle_fire", "openpr06_rifle_fire_accent"),
        ("weapon_rifle_sniper_fire", "openpr06_rifle_sniper_accent"),
        ("monster_hunter_missileattack", "openpr06_hunter_rifle_accent"),
        ("monster_hunter_snipe_1", "openpr06_hunter_sniper_accent"),
        ("weapon_autocannon_fire", "openpr06_autocannon_fire_accent"),
        ("weapon_autocannon_altfire", "openpr06_autocannon_altfire_accent"),
    ):
        require(f'"{retail}"' in entity_cpp and f'"{accent}"' in entity_cpp,
                f"Entity.cpp must map {retail} -> {accent}")

    require("g_weaponSoundVariety.GetBool()" in entity_cpp,
            "Entity.cpp must gate accent layering behind g_weaponSoundVariety")
    require("declManager->FindSound( accentShaderName, false )" in entity_cpp,
            "Entity.cpp must look up accent shader with makeDefault=false")
    require("FindWeaponShotAccentShaderName" in game_local_cpp,
            "Game_local.cpp must precache weapon accent shaders in CacheDictionaryMedia")
    require('"g_weaponSoundVariety"' in syscvar_cpp and "CVAR_ARCHIVE" in syscvar_cpp,
            "SysCvar.cpp must define archived g_weaponSoundVariety cvar")
    require("extern idCVar\tg_weaponSoundVariety;" in syscvar_h,
            "SysCvar.h must declare extern g_weaponSoundVariety")

    if failures:
        for f in failures:
            print("FAIL:", f)
        return 1
    print(f"weapon sound variety contract: OK ({len(expected)} shaders, {len(seen_wavs)} WAVs)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
