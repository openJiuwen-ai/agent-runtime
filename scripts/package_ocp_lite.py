"""Complete a staged OCP deploy ZIP before publishing it to OBS."""

import argparse
from os import link
from pathlib import Path
from tempfile import TemporaryDirectory
import re
from zipfile import ZipFile

SECURITY = Path(__file__).resolve().parents[1] / "ocp-lite-security"
REQUIRED = {"install-lite-security.sh", "verify-lite-security.sh",
            "rollback-lite-security.sh", "scc-and-rbac.yaml", "README.md",
            "lite-seccomp-profile.json", "lite-selinux-policy.cil"}
OPTIONS = {
    "SANDBOX_TYPE": "jiuwenbox-lite",
    "JIUWENBOX_LITE_SELINUX_TYPE": "jiuwenbox_lite.process",
    "JIUWENBOX_LITE_SECCOMP_LOCALHOST": "jiuwenbox-lite.json",
}


def add_options(data: bytes) -> bytes:
    text = data.decode()
    missing = [f"# {key}={value}" for key, value in OPTIONS.items()
               if not re.search(rf"(?m)^[ \t]*#?[ \t]*{key}[ \t]*=", text)]
    if not missing:
        return data
    return (text.rstrip("\n") + "\n\n# Optional OCP Lite settings. Match the installed policy.\n"
            + "\n".join(missing) + "\n").encode()


def package(source: Path, output: Path) -> None:
    # Publish only a closed archive. A hard link cannot overwrite a concurrent release.
    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / "staged.zip"
        _write_archive(source, staged)
        link(staged, output)


def _write_archive(source: Path, output: Path) -> None:
    files = {p.name: p for p in SECURITY.iterdir()
             if p.is_file() and p.suffix in {".md", ".sh", ".cil", ".json", ".yaml", ".py"}}
    if REQUIRED - files.keys():
        raise ValueError(f"missing security files: {REQUIRED - files.keys()}")
    with ZipFile(source) as src:
        candidates = [name for name in src.namelist() if name.endswith("/.env.custom")]
        if len(candidates) != 1:
            raise ValueError(f"Expected exactly one deployment .env.custom, found {len(candidates)}")
        env = candidates[0]
        root = env.removesuffix(".env.custom")
        src.getinfo(root + "deploy.sh")
        prefix = root + "ocp-lite-security/"
        with ZipFile(output, "x") as dst:
            for entry in src.infolist():
                if not entry.filename.startswith(prefix):
                    data = src.read(entry)
                    dst.writestr(entry, add_options(data) if entry.filename == env else data)
            for name, path in sorted(files.items()):
                dst.write(path, prefix + name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    package(args.source, args.output)
