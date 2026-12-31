"""离线编译并验证完整的 Windows x64 Unity 内核；不生成桌面发行包。"""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

from build_portable import READER, ROOT, VERSION, sha256
from core.kernel_files import local_folder, reader_env
from core.kernel_registry import KernelRegistry
from core.unity_selftest import selftest_unity


def build(version: str, output: Path | None) -> None:
    build_root = local_folder(ROOT / "build")
    if output:
        output = output.absolute()
        if output.suffix.lower() != ".zip" or os.path.lexists(output):
            raise RuntimeError("请指定尚不存在的 .zip 输出文件。")
        local_folder(output.parent)
    with tempfile.TemporaryDirectory(dir=build_root, prefix="kernel-") as scratch:
        stage = Path(scratch)
        subprocess.run([
            shutil.which("pwsh") or "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", ROOT / "scripts/build_bridge.ps1", "-PackageStage", stage,
            "-KernelVersion", version, "-Offline",
        ], cwd=ROOT, check=True)
        handle = KernelRegistry(reader_dir=stage / READER).resolve("unity")
        if handle.kernel_version != version:
            raise RuntimeError("编译版本不符。")
        work = stage / "check"
        work.mkdir()
        caps = selftest_unity(handle, cwd=work, env=reader_env(work, stage / "runtime"))
        print(f"Unity {version} / .NET {caps['runtime']} / {len(caps['profiles'])} profiles / CAB v3 + GRM1 OK")
        archive = stage / f"GameArkive-unity-{version}-win-x64.zip"
        names = ["kernel.json", *(row["path"] for row in handle.manifest.files)]
        with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as package:
            for name in names:
                package.write(handle.root / name, name)
        with zipfile.ZipFile(archive) as package:
            if package.namelist() != names or any(
                package.read(name) != (handle.root / name).read_bytes() for name in names
            ):
                raise RuntimeError("ZIP 内容与已验证内核不符。")
        handle.verify()
        print(f"kernel.json SHA256: {handle.manifest_sha256}")
        print(f"ZIP SHA256: {sha256(archive)}")
        if output:
            archive.rename(output)
            print(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=VERSION, help="三段数字版本号，默认使用宿主版本")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--output", type=Path, help="指定同卷 .zip 文件，不覆盖已有版本")
    target.add_argument("--check", action="store_true", help="只做隔离编译与校验")
    args = parser.parse_args()
    build(args.version, args.output)
