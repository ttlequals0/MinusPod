import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_ci_python_matches_the_image():
    image = re.search(r"^FROM python:(\d+\.\d+)", (ROOT / "admin-dashboard/Dockerfile").read_text(), re.M).group(1)
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    job = re.search(r"^  admin-dashboard:\n(.*?)(?=^  [\w-]+:\n|\Z)", ci, re.M | re.S).group(1)
    assert re.search(r'python-version: "([\d.]+)"', job).group(1) == image
