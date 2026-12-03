"""Compare a Windows binary's CodeView identity with its PDB."""

import re

from .windows import SetupError


def pdb_identity(executable, pdb, codeview, summary):
    executable_guid = re.search(r"PDBGUID:\s*\{([A-F0-9-]+)\}", codeview, re.IGNORECASE)
    executable_age = re.search(r"PDBAge:\s*(\d+)", codeview)
    pdb_guid = re.search(r"^\s*GUID:\s*\{([A-F0-9-]+)\}", summary, re.MULTILINE | re.IGNORECASE)
    pdb_age = re.search(r"^\s*Age:\s*(\d+)", summary, re.MULTILINE)
    if not all((executable_guid, executable_age, pdb_guid, pdb_age)):
        raise SetupError("Cannot read the CodeView/PDB identity.")
    if (executable_guid[1].lower(), executable_age[1]) != (pdb_guid[1].lower(), pdb_age[1]):
        raise SetupError(f"PDB {pdb} does not match {executable}.")
    if "Has Debug Info: true" not in summary or "Is incrementally linked: false" not in summary:
        raise SetupError("Expected a full PDB from a nonincremental link.")
    return {"path": str(pdb), "guid": pdb_guid[1], "age": int(pdb_age[1]), "incremental": False}
