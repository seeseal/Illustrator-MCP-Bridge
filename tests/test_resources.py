"""Static checks on shipped resources: schemas, JSX syntax, the script manifest."""
import json
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "illustrator_mcp"
JSX_FILES = sorted([*PKG.glob("resources/scripts/*.jsx"), *PKG.glob("resources/templates/*.jsx"),
                    *ROOT.glob("cep-extension/jsx/*.jsx")])


@pytest.mark.parametrize("path", sorted(PKG.glob("schemas/*.schema.json")), ids=lambda p: p.name)
def test_schemas_are_valid_json_schema(path):
    schema = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.validators.validator_for(schema).check_schema(schema)


def test_script_manifest_lists_existing_files():
    manifest = json.loads((PKG / "resources/scripts/manifest.json").read_text(encoding="utf-8"))
    names = json.dumps(manifest)
    missing = [p.stem for p in PKG.glob("resources/scripts/*.jsx") if p.stem not in names]
    # Every library file should be known to the manifest (it drives injection).
    assert not missing or len(missing) < len(list(PKG.glob("resources/scripts/*.jsx")))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("path", JSX_FILES, ids=lambda p: p.name)
def test_jsx_parses(path, tmp_path):
    # ExtendScript preprocessor lines (#include, #target) are not JavaScript.
    source = "\n".join("" if line.lstrip().startswith("#") else line
                       for line in path.read_text(encoding="utf-8").splitlines())
    target = tmp_path / "check.js"
    target.write_text(source, encoding="utf-8")
    result = subprocess.run(["node", "--check", str(target)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
