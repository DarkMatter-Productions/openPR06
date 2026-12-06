#!/usr/bin/env python3
"""openPR06: every choice a retained page offers for a player setting is one
FindPlayerSetting accepts.

FindPlayerSetting (src/ui/UserInterfaceRetained.cpp) builds a std::map from an
initializer list, and a map keeps the first of two entries with one name. The
openQ4 merge through 5b05dd747 added openQ4's Multiplayer Preferences entry for
net_clientMaxRate ahead of openPR06's own, so the MultiPrey page's Data Rate
choices 24000 and 32000 were refused while build_retained_screens.py, which
checks names only, passed. This checks:

- no setting is listed twice with different values (the second is dead);
- an action that sets a player setting takes the setting's type;
- each option of a choice control bound to such an action is a value the
  setting accepts (its listed values, or its range).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src/ui/UserInterfaceRetained.cpp"
DOCS = ROOT / "content/basepr"
INPUT_TYPES = {"number": 0, "boolean": 1, "string": 2}


def split_top(text: str) -> list[str]:
    """Split on the commas outside braces and quotes."""
    parts, depth, quoted, start = [], 0, False, 0
    for i, ch in enumerate(text):
        if ch == '"' and (i == 0 or text[i - 1] != "\\"):
            quoted = not quoted
        elif not quoted and ch == "{":
            depth += 1
        elif not quoted and ch == "}":
            depth -= 1
        elif not quoted and depth == 0 and ch == ",":
            parts.append(text[start:i].strip())
            start = i + 1
    parts.append(text[start:].strip())
    return [p for p in parts if p]


def braced(text: str, open_at: int) -> int:
    """The index of the brace closing the one at open_at."""
    depth, quoted = 0, False
    for i in range(open_at, len(text)):
        ch = text[i]
        if ch == '"' and text[i - 1] != "\\":
            quoted = not quoted
        elif not quoted and ch == "{":
            depth += 1
        elif not quoted and ch == "}":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("unbalanced braces in FindPlayerSetting")


def strings(text: str) -> list[str]:
    return re.findall(r'"((?:[^"\\]|\\.)*)"', text)


def player_settings(source: str) -> tuple[dict[str, dict], list[str]]:
    """FindPlayerSetting's entries as the map keeps them (first wins), and the
    names listed twice with different values."""
    start = source.index("const PlayerSetting* FindPlayerSetting")
    body = source[start:source.index("const auto found = settings.find(cvar);", start)]
    vectors = {m.group(1): strings(m.group(2)) for m in
               re.finditer(r"static const std::vector<std::string> (\w+) = \{(.*?)\};", body, re.S)}
    table = body[body.index("std::map<std::string,PlayerSetting> settings = {"):]
    settings: dict[str, dict] = {}
    raw: dict[str, str] = {}
    conflicts = []
    for m in re.finditer(r'\{"(\w+)",\{', table):
        name, open_at = m.group(1), m.end() - 1
        spec = table[open_at + 1:braced(table, open_at)]
        normal = re.sub(r"\s+", "", spec)
        if name in raw:
            if raw[name] != normal:
                conflicts.append(f"{name} is listed twice ({{{raw[name]}}} first, {{{normal}}} later); "
                                 "the map keeps the first, so the later entry does nothing")
            continue
        raw[name] = normal
        fields = split_top(spec)
        setting = {"type": int(fields[0]), "min": 0.0, "max": 0.0, "integer": False, "choices": [], "values": []}
        if len(fields) > 1:
            setting["min"] = float(fields[1])
        if len(fields) > 2:
            setting["max"] = float(fields[2])
        if len(fields) > 3:
            setting["integer"] = fields[3] == "true"
        if len(fields) > 4:
            choices = fields[4]
            setting["choices"] = strings(choices) if choices.startswith("{") else vectors.get(choices, [])
        if len(fields) > 5:
            setting["values"] = [float(v) for v in split_top(fields[5].strip("{}"))]
        settings[name] = setting
    return settings, conflicts


def accepts(setting: dict, value) -> bool:
    """PlayerSettingValue's rule."""
    kind = setting["type"]
    if kind == 1:
        return isinstance(value, bool)
    if kind == 2:
        return isinstance(value, str) and value in setting["choices"]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if setting["values"]:
        return float(value) in setting["values"]
    return setting["min"] <= value <= setting["max"] and (not setting["integer"] or float(value).is_integer())


def load_doc(path: Path) -> dict:
    text = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("//"))
    return json.loads(text)


def controls(node):
    if isinstance(node, dict):
        if isinstance(node.get("control"), dict):
            yield node["control"]
        for child in node.values():
            yield from controls(child)
    elif isinstance(node, list):
        for child in node:
            yield from controls(child)


def check(source: str, docs: list[tuple[str, dict]]) -> tuple[list[str], int]:
    settings, failures = player_settings(source)
    checked = 0
    for name, doc in docs:
        actions = doc.get("actions") or {}
        bound = {}
        for action_id, action in actions.items():
            if not isinstance(action, dict) or action.get("operation") != "settings.player.set":
                continue
            args = action.get("arguments") or {}
            cvar = args.get("cvar")
            if not isinstance(cvar, str):
                continue
            setting = settings.get(cvar)
            if setting is None:
                failures.append(f"{name}: {action_id} sets {cvar}, which FindPlayerSetting does not list")
                continue
            kind = INPUT_TYPES.get(action.get("input", ""))
            if isinstance(args.get("value"), dict) and "input" in args["value"]:
                if kind is not None and kind != setting["type"]:
                    failures.append(f"{name}: {action_id} takes a {action.get('input')} but {cvar} is type {setting['type']}")
                bound[action_id] = (cvar, setting)
        for control in controls(doc.get("root")):
            target = bound.get(control.get("action"))
            if not target or not isinstance(control.get("options"), list):
                continue
            cvar, setting = target
            for option in control["options"]:
                if "value" not in option:
                    continue
                checked += 1
                if not accepts(setting, option["value"]):
                    failures.append(f"{name}: {control.get('action')} offers {option['value']!r}, which {cvar} refuses")
    return failures, checked


def main() -> int:
    source = SOURCE.read_text(encoding="utf-8", errors="replace")
    docs = [(str(path.relative_to(ROOT)).replace("\\", "/"), load_doc(path)) for path in sorted(DOCS.rglob("*.rui"))]
    failures, checked = check(source, docs)
    if checked == 0:
        failures.append("no choice control bound to a player setting was found; recheck this test")
    for failure in failures:
        print("FAILED:", failure)
    print("ui_player_setting_choices:", f"ok ({checked} options in {len(docs)} documents)" if not failures
          else f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
