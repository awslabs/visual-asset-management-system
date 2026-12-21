#  Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
#  SPDX-License-Identifier: Apache-2.0

"""The pipeline images apply OS security updates at build time.

- The 3D basic conversion Lambda image (Amazon Linux 2023) upgrades the packages with open advisories
  from one named Amazon Linux release, so two builds of one commit hold the same packages.
- The 3D thumbnail image (Debian) runs `apt-get upgrade -y` before it installs anything, in the same
  layer, and moves to the current pinned base digest.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BASIC = REPO_ROOT / "backendPipelines/conversion/3dBasic/lambdaContainer/Dockerfile"
THUMBNAIL = REPO_ROOT / "backendPipelines/preview/3dThumbnail/container/Dockerfile"

ADVISORY_PACKAGES = {"rpm", "rpm-libs", "glibc", "glibc-common", "gpgme", "krb5-libs", "sqlite-libs", "libyaml"}


def _instructions(path):
    """Dockerfile instructions with comments dropped and continuation lines joined."""
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#")]
    return re.sub(r"\\\n", " ", "\n".join(lines)).splitlines()


def test_basic_image_upgrades_advisory_packages_from_a_named_release():
    upgrades = [ln for ln in _instructions(BASIC) if "dnf upgrade" in ln]
    assert len(upgrades) == 1
    words = upgrades[0].split()
    assert re.search(r"--releasever=2023\.12\.\d{8}\b", upgrades[0])
    assert ADVISORY_PACKAGES <= set(words)


def test_thumbnail_image_upgrades_debian_packages_before_installing():
    layer = next(ln for ln in _instructions(THUMBNAIL) if "apt-get install" in ln)
    assert layer.index("apt-get upgrade -y") < layer.index("apt-get install")


def test_thumbnail_image_pins_the_current_base_digest():
    text = THUMBNAIL.read_text(encoding="utf-8")
    assert "sha256:cb33f7f771ecec2ef1225cf39b159591a040391bd73e4c01f00fdfc4c47611d2" in text
    assert "sha256:78387bc3881b8273120a12ebe6c1ab22b018ccc2c9adf565ae1ac9b536e184ea" not in text
