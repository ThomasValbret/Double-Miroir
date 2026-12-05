"""Native console executable and no-GUI source entrypoint."""
import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from manager_core import Manager, WINDOWS, default_root, safe_extract, file_hash
from console_manager import menu


def main():
    parser=argparse.ArgumentParser(description="Double-Miroir console installer")
    parser.add_argument("--root",type=Path,default=default_root())
    parser.add_argument("--verify-bundle",type=Path)
    args=parser.parse_args()
    temporary=None
    if getattr(sys,"frozen",False):
        root=Path(sys._MEIPASS)
    else:
        from prepare_bundle import prepare
        temporary=tempfile.TemporaryDirectory(prefix="dm-console-")
        root=prepare(Path(temporary.name))
    try:
        bundle=root/"project.zip"
        uv=root/("uv.exe" if WINDOWS else "uv")
        pixi=root/("pixi.exe" if WINDOWS else "pixi")
        if args.verify_bundle:
            with tempfile.TemporaryDirectory() as work:
                safe_extract(bundle,Path(work)/"source")
                m=Manager(work,bundle=bundle,uv=uv,pixi=pixi)
                report={"archive_sha256":file_hash(bundle),"uv":m.command([uv,"--version"]),
                        "pixi":m.command([pixi,"--version"])}
            args.verify_bundle.write_text(json.dumps(report),encoding="utf-8")
            return 0
        return menu(Manager(args.root,bundle=bundle,uv=uv,pixi=pixi,log=print))
    finally:
        if temporary:temporary.cleanup()


if __name__=="__main__":
    raise SystemExit(main())
