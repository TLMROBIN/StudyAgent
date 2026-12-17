#!/usr/bin/env python3
"""Stage an assets-only Docker context from extracted StudyAgent frontend roots."""

import argparse
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory


def stage_assets(output: Path, roots: list[Path]) -> None:
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "context"
        assets = stage / "assets"
        assets.mkdir(parents=True)
        for root in roots:
            source = root / "assets"
            if not (root / "index.html").is_file() or source.is_symlink() or not source.is_dir():
                raise ValueError(f"{root} is not an extracted frontend root")
            for path in source.rglob("*"):
                if path.is_symlink():
                    raise ValueError(f"Unexpected symlink: {path}")
                if not path.is_file():
                    continue
                target = assets / path.relative_to(source)
                if target.exists():
                    if path.read_bytes() != target.read_bytes():
                        raise ValueError(f"Different content at the same asset URL: {target.relative_to(stage)}")
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                target.chmod(0o644)
        for directory in (assets, *(item for item in assets.rglob("*") if item.is_dir())):
            directory.chmod(0o755)
        (stage / "Dockerfile").write_text(
            "ARG FRONTEND_IMAGE\n"
            "FROM ${FRONTEND_IMAGE}\n"
            "COPY assets/ /usr/share/nginx/html/assets/\n",
            encoding="utf-8",
        )
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for Docker build context")
    parser.add_argument("roots", nargs="+", type=Path, help="extracted frontend roots, including the target image")
    args = parser.parse_args()
    stage_assets(args.output, args.roots)
