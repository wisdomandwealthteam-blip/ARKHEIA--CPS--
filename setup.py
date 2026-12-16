"""Install the integrated CPS backend and emergence engine without path hacks."""
from pathlib import Path

from setuptools import find_packages, setup

ROOT = Path(__file__).resolve().parent
requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()

setup(
    name="cps-backend-with-emergence",
    version="0.2.0",
    description="Tier-gated CPS backend with audited absorbing Markov assessments",
    long_description=(ROOT / "README.md").read_text(encoding="utf-8"),
    long_description_content_type="text/markdown",
    packages=find_packages(include=["cps_backend", "cps_backend.*", "emergence", "emergence.*"]),
    package_data={"cps_backend": ["requirements.txt"]},
    install_requires=[line for line in requirements if line and not line.startswith("#")],
    extras_require={"test": ["pytest>=8.0.0", "httpx>=0.27.0"]},
    python_requires=">=3.10",
)
