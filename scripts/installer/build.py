"""Produce a portable, native one-file graphical installer on the current OS."""
import argparse
import os
import platform
import subprocess
import sys
from pathlib import Path

from prepare_bundle import prepare


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,default=Path("dist"))
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[2]
    assets=prepare(root/"build"/"installer-payload")
    output=args.output.resolve()
    name="Double-Miroir-Setup-"+("windows" if os.name=="nt" else "linux")+"-"+(
        "arm64" if platform.machine().lower() in {"arm64","aarch64"} else "x64")
    uv=assets/("uv.exe" if os.name=="nt" else "uv")
    pixi=assets/("pixi.exe" if os.name=="nt" else "pixi")
    subprocess.run([sys.executable,"-m","PyInstaller","--noconfirm","--clean","--onefile","--windowed",
        "--name",name,"--distpath",str(output),"--workpath",str(root/"build"/"installer-pyinstaller"),
        "--specpath",str(root/"build"),"--add-binary",str(uv)+":.",
        "--add-binary",str(pixi)+":.",
        "--add-data",str(assets/"project.zip")+":.",
        str(root/"scripts/installer/manager.py")],cwd=root,check=True)
    executable=output/(name+(".exe" if os.name=="nt" else ""))
    import hashlib
    with executable.open("rb") as f: digest=hashlib.file_digest(f,"sha256").hexdigest()
    (output/(executable.name+".sha256")).write_text(digest+"  "+executable.name+"\n",encoding="ascii")
    print(executable)
    # Separate console binary: Windows --windowed has no standard streams.
    console=name.replace("Setup-","Console-")
    subprocess.run([sys.executable,"-m","PyInstaller","--noconfirm","--clean","--onefile","--console",
        "--name",console,"--distpath",str(output),"--workpath",str(root/"build"/"console-pyinstaller"),
        "--specpath",str(root/"build"),"--add-binary",str(uv)+":.","--add-binary",str(pixi)+":.",
        "--add-data",str(assets/"project.zip")+":.",str(root/"scripts/installer/console_entry.py")],
        cwd=root,check=True)
    executable=output/(console+(".exe" if os.name=="nt" else ""))
    with executable.open("rb") as f:digest=hashlib.file_digest(f,"sha256").hexdigest()
    (output/(executable.name+".sha256")).write_text(digest+"  "+executable.name+"\n",encoding="ascii")
    print(executable)


if __name__=="__main__":
    main()
