"""用户导出路径、冲突处理和文件复制。"""

from __future__ import annotations

import filecmp
import shutil
from pathlib import Path

from .contracts import safe_name, scoped


class ExportFiles:
    def __init__(self, directory: str | Path, data: Path, libraries: list[dict]):
        raw = str(directory or "").strip().strip('"')
        if not raw:
            raise ValueError("请先选择导出目标文件夹。")
        self.protected = [data.resolve(), *(Path(lib["path"]).resolve() for lib in libraries if lib.get("path"))]
        self.root = self.check(Path(raw))
        if self.root.exists() and not self.root.is_dir():
            raise ValueError("导出目标必须是一个文件夹。")

    def check(self, path: Path) -> Path:
        target = path.resolve()
        if any(target.is_relative_to(root) for root in self.protected):
            raise ValueError("不能导出到游戏安装目录或工具数据目录内部。")
        return target

    def folder(self, name: str) -> Path:
        return self.check(scoped(self.root, safe_name(name)))

    def unique(self, folder: Path, stem: str, suffix: str, reserved: set[Path] | None = None) -> Path:
        name = stem + suffix
        counter = 2
        while (folder / name).exists() or (folder / name).is_symlink() or (reserved and folder / name in reserved):
            name = f"{stem}_{counter}{suffix}"
            counter += 1
        return self.check(scoped(folder, name))

    def copy(self, files: list[tuple[Path, Path]]) -> None:
        # 先验证所有目标和来源，再创建任何目录。独占创建，不覆盖已有导出。
        for source, target in files:
            self.check(target)
            if not source.is_file():
                raise FileNotFoundError(f"缺少导出文件：{source.name}")
        created = []
        try:
            for source, target in files:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open("rb") as src, target.open("xb") as dest:
                    created.append(target)
                    shutil.copyfileobj(src, dest, 1024 * 1024)
        except OSError:
            for path in created:
                path.unlink(missing_ok=True)
            raise

    def model(self, name: str, stem: str, fbx: Path, images: list[Path], fmt: str = "fbx") -> dict:
        folder = self.folder(name)
        for image in images:
            if not image.is_file():
                raise FileNotFoundError(f"FBX 引用的贴图缺失：{image.name}")
            dest = self.check(scoped(folder, image.name))
            if dest.exists() and (not dest.is_file() or not filecmp.cmp(image, dest, shallow=False)):
                # FBX 内部引用原文件名，不能把冲突的 PNG 单独改名。
                folder = self.unique(folder, stem, "")
                break
        target = self.unique(folder, stem, {"fbx": ".fbx", "fbx-animation": ".fbx", "glb": ".glb"}[fmt])
        pairs = [(src, scoped(folder, src.name)) for src in images if not (folder / src.name).exists()]
        self.copy([*pairs, (fbx, target)])
        return {
            "path": str(target), "folder": str(folder), "export_root": str(self.root), "name": target.name,
            "textures": len(pairs), "reused_textures": len(images) - len(pairs),
        }

    def textures(self, name: str, source_dir: Path, textures: list[dict], single: bool) -> dict:
        folder = self.check(scoped(self.folder(name), "textures"))
        files = []
        reserved = set()
        for tex in textures:
            source = scoped(source_dir, tex["name"])
            group = folder if single else scoped(folder, "BaseColor" if tex.get("is_diffuse") else "Other")
            target = self.unique(group, source.stem, source.suffix, reserved)
            reserved.add(target)
            files.append((source, target))
        self.copy(files)
        exported = [str(target) for _, target in files]
        return {
            "folder": str(folder), "export_root": str(self.root),
            "path": exported[0] if len(exported) == 1 else str(folder),
            "count": len(exported), "files": exported,
        }
