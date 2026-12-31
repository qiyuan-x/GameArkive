"""生成 Windows x64 便携版。只从新的构建暂存目录组装，不读取本地游戏库。"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from importlib.metadata import distribution
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from core.engine_reader import EngineReader
from core.kernel_files import reader_env
from core.kernel_registry import KernelRegistry
from core.reader_protocol import KernelManifest
from core.unity_selftest import (
    ABI, BRIDGE, FEATURES, FIXTURES, FORMATS, LICENSES, NATIVE, RUNTIME, VC_RUNTIME, selftest_unity,
)

VERSION = (ROOT / "src/core/VERSION").read_text(encoding="ascii").strip()
READER = Path("readers/AnimeStudio")
BUNDLED = Path("readers/unity")


def version_resource() -> str:
    numbers = tuple(map(int, VERSION.split("."))) + (0,)
    fields = {
        "ProductName": "GameArkive", "FileDescription": "GameArkive",
        "ProductVersion": VERSION, "FileVersion": VERSION, "OriginalFilename": "GameArkive.exe",
    }
    strings = ", ".join(f"StringStruct({k!r}, {v!r})" for k, v in fields.items())
    return f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0,
                      OS=0x40004, fileType=1, subtype=0, date=(0,0)),
    kids=[StringFileInfo([StringTable('040904B0', [{strings}])]),
          VarFileInfo([VarStruct('Translation', [1033, 1200])])])"""


def builtin_mappings() -> list[Path]:
    src = ROOT / "src"
    return sorted(p.relative_to(src) for p in (src / "games").glob("*/mappings/*.json") if p.is_file())


def build_window(stage: Path) -> Path:
    version = stage / "version.txt"
    version.write_text(version_resource(), encoding="utf-8")
    command = [
        sys.executable, "-B", "-m", "PyInstaller", "--clean", "--noconfirm", "--windowed",
        "--onedir", "--contents-directory", "app", "--name", "GameArkive", "--noupx",
        "--version-file", str(version), "--icon", str(ROOT / "src/gui/assets/app.ico"),
        "--paths", str(ROOT / "src"),
        "--specpath", str(stage), "--distpath", str(stage / "out"), "--workpath", str(stage / "pyi"),
        "--log-level", "WARN", "--hidden-import", "webview.platforms.edgechromium",
        "--hidden-import", "webview.platforms.winforms", "--hidden-import", "clr",
        "--collect-binaries", "pythonnet",
    ]
    for module in ("PyQt5", "PyQt6", "PySide2", "PySide6", "webview.platforms.qt",
                   "webview.platforms.cef", "tkinter", "numpy", "matplotlib", "PIL", "IPython", "pytest"):
        command.extend(["--exclude-module", module])
    for source, dest in (
        ("core/VERSION", "core"), ("gui/web", "gui/web"), ("gui/assets/app.ico", "gui/assets"),
        *((path, path.parent.as_posix()) for path in builtin_mappings()),
    ):
        command.extend(["--add-data", f"{ROOT / 'src' / source};{dest}"])
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", TEMP=str(stage), TMP=str(stage),
               PYINSTALLER_CONFIG_DIR=str(stage / "cache"))
    subprocess.run([*command, str(ROOT / "run.py")], cwd=ROOT, env=env, check=True)
    return stage / "out/GameArkive"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def assemble_reader(upstream: Path, root: Path, version: str | None = None) -> None:
    """只从本次发布输出选取运行文件。不要把解压目录里的其他程序写进清单。"""
    source = upstream / "bin"
    target = root / "bin"
    root.mkdir(parents=True)
    shutil.copyfile(upstream / "LICENSE", root / "LICENSE")
    if version:
        (root / "licenses").mkdir()
        shutil.copyfile(ROOT / "LICENSE", root / "licenses/GameArkive.txt")
        shutil.copyfile(ROOT / "THIRD-PARTY.md", root / "licenses/THIRD-PARTY.md")
        (root / "fixtures").mkdir()
        for name, content in FIXTURES.items():
            (root / name).write_bytes(content)
    deps = json.loads((source / f"{BRIDGE}.deps.json").read_text(encoding="utf-8-sig"))
    packages = deps["targets"][deps["runtimeTarget"]["name"]]
    names = [file for package in packages.values() for file in package.get("runtime", {})]
    if any(Path(name).name != name or not name.endswith(".dll") for name in names):
        raise RuntimeError("Bridge 托管依赖路径异常")
    for name in [*names, *NATIVE, f"{BRIDGE}.exe", f"{BRIDGE}.deps.json", f"{BRIDGE}.runtimeconfig.json"]:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target / name)
    for name in VC_RUNTIME:
        shutil.copyfile(Path(sys.base_prefix) / name, target / name)

    # 声明宿主预期契约，不能先运行待校验内核、再无条件采信它自报的能力。
    files = [{"path": path.relative_to(root).as_posix(), "size": path.stat().st_size, "sha256": sha256(path)}
             for path in sorted(root.rglob("*")) if path.is_file()]
    manifest = {
        "manifest_version": 1, "kernel_id": "gamearkive.unity", "engine": "unity",
        "kernel_version": version or VERSION, "upstream_version": "AnimeStudioUltimate-1.8.1",
        "protocol_version": 2, "protocol_minor": 0, "rid": "win-x64", "entry": f"bin/{BRIDGE}.exe",
        "runtime": RUNTIME, "supported_formats": FORMATS, "features": FEATURES, "reader_abi": ABI,
        "licenses": LICENSES if version else ["LICENSE"], "files": files,
    }
    (root / "kernel.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    KernelManifest.load(root)


def add_reader(stage: Path, app: Path, destination: Path = READER) -> None:
    source = stage / READER
    manifest = KernelManifest.load(source)
    for name in ["kernel.json", *(item["path"] for item in manifest.files)]:
        target = app / destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    shutil.copytree(stage / "runtime", app / "runtime")


def add_notices(app: Path) -> None:
    notices = app / "licenses"
    notices.mkdir()
    shutil.copyfile(ROOT / "LICENSE", notices / "LICENSE")
    shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python.txt")
    text = (ROOT / "THIRD-PARTY.md").read_text(encoding="utf-8")
    text = text.replace("src/gui/web/vendor/", "../gui/web/vendor/")
    text = text.replace("scripts/dependencies.json", "dependencies.json")
    text = text.replace("docs/COLLECTIONS.md", "COLLECTIONS.md")
    text = text.replace("docs/licenses/", "")
    (notices / "THIRD-PARTY.md").write_text(text, encoding="utf-8")
    for path in ("scripts/dependencies.json", "docs/COLLECTIONS.md", "docs/licenses/proxy_tools.LICENSE"):
        shutil.copyfile(ROOT / path, notices / Path(path).name)
    components = ["pywebview", "pythonnet", "clr_loader", "cffi", "pycparser",
                  "typing_extensions", "bottle", "pyinstaller"]
    for optional, folder in (("bcrypt", "bcrypt"), ("cryptography", "cryptography"), ("markupsafe", "markupsafe"),
                             ("pywin32", "win32"), ("tornado", "tornado"), ("setuptools", "setuptools")):
        if (app / folder).is_dir():
            components.append(optional)
    for name in components:
        dist = distribution(name)
        for file in dist.files or ():
            if file.name.lower().startswith(("license", "copying", "notice")):
                leaf = file.name if file.name.lower().endswith(".txt") else file.name + ".txt"
                dest = notices / f"{name}-{dist.version}-{leaf}"
                if dest.exists():
                    dest = notices / f"{name}-{dist.version}-{file.parent.parent.name}-{leaf}"
                shutil.copyfile(file.locate(), dest)


def verify(folder: Path, stage: Path, destination: Path = READER) -> None:
    app = folder / "app"
    if {p.name for p in folder.iterdir()} != {"app", "GameArkive.exe"}:
        raise RuntimeError("便携版顶层目录不符合预期")
    for name in ("core/VERSION", "gui/web/index.html", *builtin_mappings(),
                 "webview/lib/Microsoft.Web.WebView2.Core.dll", "pythonnet/runtime/Python.Runtime.dll",
                 "runtime/ThirdPartyNotices.txt", destination / "LICENSE"):
        if not (app / name).is_file():
            raise FileNotFoundError(name)
    for item in app.rglob("*"):
        if item.name in {"data", "settings.json", "CNKeys.json", ".env"} or item.suffix.lower() in {
            ".fbx", ".motion", ".blk", ".bundle", ".mp4", ".sqlite", ".log",
        }:
            raise RuntimeError(f"发现非发布文件：{item.relative_to(folder)}")
    env = reader_env(stage, app / "runtime")
    handle = KernelRegistry(reader_dir=app / destination).resolve("unity")
    exe = handle.entry_path
    for path in handle.root.rglob("*"):
        if path.name.startswith(("Mono.Cecil", "ReaderPolicy")) or (path.suffix.lower() == ".exe" and path != exe):
            raise RuntimeError(f"便携包包含多余的读取器构建工具或程序：{path.name}")

    def snapshot():
        return {p: (p.stat().st_mtime_ns, sha256(p) if p.is_file() else None) for p in folder.rglob("*")}

    before = snapshot()
    if destination == BUNDLED:
        with tempfile.TemporaryDirectory(dir=stage) as work:
            selftest_unity(handle, cwd=Path(work), env=reader_env(Path(work), app / "runtime"))
    EngineReader(handle, env=env, cwd=stage).capabilities()
    output = subprocess.check_output([exe, "games"], cwd=stage, env=env, timeout=30)
    if "ZZZ" not in json.loads(output):
        raise RuntimeError("内置读取器未返回预期的游戏列表")
    result = subprocess.check_output([exe, "selftest"], cwd=stage, env=env, timeout=30)
    if json.loads(result).get("ok") is not True:
        raise RuntimeError("内置读取器自检失败")
    if snapshot() != before:
        raise RuntimeError("内置读取器验证期间修改了程序目录")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="只做隔离构建和检查，不生成发布包")
    parser.add_argument("--assemble-reader", nargs=2, type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--kernel-version", default=VERSION, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("需要 Windows x64 版 Python")
    if args.assemble_reader:
        source, root = args.assemble_reader
        assemble_reader(source, root, args.kernel_version)
        handle = KernelRegistry(reader_dir=root).resolve("unity")
        with tempfile.TemporaryDirectory(dir=source.parent) as work:
            selftest_unity(handle, cwd=Path(work))
        print(f"kernel.json: {len(handle.manifest.files)} files, SHA-256 + protocol v2 OK: {root}")
        return
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    if build.resolve() != build:
        raise RuntimeError("构建目录不能重定向")
    # 每次使用空目录，不复用、不清理正在运行的开发版读取器。
    with tempfile.TemporaryDirectory(dir=build, prefix="portable-") as temp:
        stage = Path(temp).resolve()
        if stage.parent != build:
            raise RuntimeError("暂存目录超出构建目录")
        subprocess.run([shutil.which("pwsh") or "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", ROOT / "scripts/build_bridge.ps1", "-PackageStage", stage], cwd=ROOT, check=True)
        folder = build_window(stage)
        add_reader(stage, folder / "app", BUNDLED)
        add_notices(folder / "app")
        verify(folder, stage, BUNDLED)
        print(f"GameArkive {VERSION} 便携版检查通过。")
        if args.check:
            return
        out = ROOT / "dist"
        out.mkdir(exist_ok=True)
        if out.resolve() != out:
            raise RuntimeError("发布目录不能重定向")
        archive = stage / f"GameArkive-{VERSION}-win-x64.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for item in sorted(folder.rglob("*")):
                if item.is_file():
                    package.write(item, item.relative_to(folder.parent))
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.replace(out / archive.name)
        print(f"{out / archive.name}\nSHA256: {digest}")


if __name__ == "__main__":
    main()
