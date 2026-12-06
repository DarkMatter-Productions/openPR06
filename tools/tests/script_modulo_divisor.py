#!/usr/bin/env python3
"""openPR06: a script's % tests the integer it divides by.

The interpreter's OP_MOD_F tested the float divisor against 0.0f and then
divided by the truncated integer, so any divisor between -1 and 1 (x % 0.5)
raised an integer divide fault that took the game down; INT_MIN % -1 faults the
same way. The compiler folded two constants with no test at all, so "% 0" in a
script faulted while it compiled. openQ4 fixed its copy in 2f49adc6c. This pins
both sites in PREY's script engine.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")


def main() -> int:
    failures = []

    interpreter = read("src/game/script/Script_Interpreter.cpp")
    m = re.search(r"case OP_MOD_F:\n(.*?)\n\t\t\tbreak;", interpreter, re.S)
    if not m:
        failures.append("Script_Interpreter.cpp has no OP_MOD_F case to check")
    else:
        case = m.group(1)
        if "const int divisor = static_cast<int>( *var_b.floatPtr );" not in case or "divisor == 0" not in case:
            failures.append("the interpreter's % does not test the integer divisor for 0")
        if "divisor == -1" not in case:
            failures.append("the interpreter's % does not answer a divisor of -1 (INT_MIN % -1 faults)")
        if "% static_cast<int>( *var_b.floatPtr )" in case:
            failures.append("the interpreter's % still divides by the untested truncated float")

    compiler = read("src/game/script/Script_Compiler.cpp")
    m = re.search(r"case OP_MOD_F: \{\n(.*?)\n\t\t\}", compiler, re.S)
    if not m:
        failures.append("Script_Compiler.cpp's constant folding has no checked OP_MOD_F case")
    else:
        case = m.group(1)
        zero = case.find("divisor == 0")
        error = case.find('Error( "Divide by zero" )')
        divide = case.find("% divisor")
        if not (0 <= zero < error < divide):
            failures.append("the compiler folds % without raising an error for a zero integer divisor first")
        if "divisor == -1" not in case:
            failures.append("the compiler folds % without answering a divisor of -1")
    if re.search(r"case OP_MOD_F:\s+c\._float = \(int\)", compiler):
        failures.append("the compiler still folds % unchecked")

    for failure in failures:
        print("FAILED:", failure)
    print("script_modulo_divisor:", "ok" if not failures else f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
