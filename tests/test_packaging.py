"""Verify standard installation works independently of the source directory."""
import json
from pathlib import Path
import subprocess
import sys


def test_installed_packages_import_in_isolated_python_outside_project(tmp_path):
    code = '''
import json
from importlib.metadata import distribution
from pathlib import Path
import cps_backend
import emergence
from cps_backend.main import app
print(json.dumps({
    "backend": str(Path(cps_backend.__file__).resolve()),
    "engine": str(Path(emergence.__file__).resolve()),
    "version": distribution("cps-backend-with-emergence").version,
    "engine_version": emergence.__version__,
    "requirements": distribution("cps-backend-with-emergence").requires,
}))
'''
    result = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path,
                            capture_output=True, text=True, check=True)
    installed = json.loads(result.stdout.strip().splitlines()[-1])
    assert "site-packages" in installed["backend"]
    assert "site-packages" in installed["engine"]
    assert installed["version"] == installed["engine_version"] == "0.2.0"
    assert any(requirement.startswith("numpy>=1.26.0") for requirement in installed["requirements"])


def test_backend_and_root_requirements_are_identical():
    root = Path(__file__).resolve().parents[1]
    assert (root / "requirements.txt").read_text() == (root / "cps_backend/requirements.txt").read_text()
    requirements = (root / "requirements.txt").read_text().splitlines()
    assert len(requirements) == len(set(requirements))
    assert "numpy>=1.26.0" in requirements


def test_production_sources_do_not_modify_python_import_paths():
    root = Path(__file__).resolve().parents[1]
    for package in ("cps_backend", "emergence"):
        for source in (root / package).rglob("*.py"):
            content = source.read_text()
            assert "sys.path.append" not in content, source
            assert "sys.path.insert" not in content, source
