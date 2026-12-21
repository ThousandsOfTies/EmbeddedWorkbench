"""Windows host inputs shared by the OpenVMM guest launchers."""

import hashlib
import os
from pathlib import Path

HERE = Path(os.environ["EVV_OPENVMM_HOME"])
VMM = HERE / "openvmm.exe"
IMAGE = HERE.parent / "wsl-kernel" / "Image"
VMM_HASH = "6ccada57bdf2983667af3cc7cffc27b413e786d604168b6134d5d1ec4b8334e6"
IMAGE_HASH = "35275cb6c07931ef0e0d086e9cd2c58ce8db9572ea4c07771e05f18571ac837b"


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_inputs(group, inputs):
    for name, wanted in inputs.items():
        # The original proof-of-concept manifests use a workspace-relative init.py.
        source = (Path(__file__).with_name(f"init_{group}.py") if name == "@init"
                  else HERE.parent / name)
        if not source.is_file() or digest(source) != wanted:
            raise SystemExit(f"Stale {group} image ({source}). Rebuild with "
                             "evv sim build --simulator openvmm")
