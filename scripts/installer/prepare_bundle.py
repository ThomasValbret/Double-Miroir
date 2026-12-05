"""Build the exact Git checkout into an installer payload. No secrets/.git/.env."""
import argparse
import os
import shutil
import subprocess
from pathlib import Path


def prepare(target):
    root=Path(__file__).resolve().parents[2]
    target=Path(target).resolve()
    target.mkdir(parents=True,exist_ok=True)
    uv=shutil.which("uv")
    if not uv:
        raise RuntimeError("uv must be installed in the build environment")
    shutil.copy2(uv,target/("uv.exe" if os.name=="nt" else "uv"))
    pixi=shutil.which("pixi")
    if not pixi:
        raise RuntimeError("Pixi must be installed in the build environment")
    shutil.copy2(pixi,target/("pixi.exe" if os.name=="nt" else "pixi"))
    subprocess.run(["git","archive","--format=zip","-o",str(target/"project.zip"),"HEAD",
                    "README.md","LICENSE","pyproject.toml","src","db","sandbox/images","evals","scripts/installer/managed_server.py"],
                   cwd=root,check=True)
    return target


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("target",type=Path)
    prepare(parser.parse_args().target)
