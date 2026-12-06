#!/usr/bin/env python3
"""openPR06: an ASE mesh keeps the node transform its normals are turned by.

A GEOMOBJECT lists *NODE_TM before *MESH. ASE_KeyNODE_TM stores the rows in
mesh.transform and ASE_KeyMESH_NORMALS multiplies every face and vertex normal
by it. openQ4 changed the reset at *MESH from sizeof( pointer ) to the whole
mesh, which zeroed that transform first: every normal of every ASE model came
out zero, and with normalsParsed set nothing regenerated them, so lotaa's sand
and rock models went black under the sun. This pins the transform surviving
the reset.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    failures = []
    source = (ROOT / "src/renderer/Model_ase.cpp").read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")

    m = re.search(r'else if \( !strcmp\( token, "\*MESH" \) \)\n\t\{\n(.*?)\n\t\}', source, re.S)
    if not m:
        failures.append("ASE_KeyGEOMOBJECT has no *MESH branch to check")
    else:
        branch = m.group(1)
        reset = branch.find("memset( ase.currentMesh, 0,")
        save = branch.find("ase.currentMesh->transform, sizeof(")
        restore = branch.find("memcpy( ase.currentMesh->transform,")
        if reset < 0:
            failures.append("the *MESH branch no longer resets the mesh; recheck what it keeps")
        elif not (0 <= save < reset < restore):
            failures.append("the *MESH reset clears mesh.transform, which *NODE_TM set and the normals need")

    for row in range(3):
        if f"pMesh->transform[{row}][0]" not in source:
            failures.append(f"ASE_KeyMESH_NORMALS no longer turns normals by transform row {row}; recheck this test")

    for failure in failures:
        print("FAILED:", failure)
    print("model_ase_node_transform:", "ok" if not failures else f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
