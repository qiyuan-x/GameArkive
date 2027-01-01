"""审定的 Unity Reader 契约及合成输入；不能作为来源认证的替代品。"""

import json
import re
import struct
from pathlib import Path

from .reader_protocol import (
    PROTOCOL_MISMATCH, READER_ERROR, RUNTIME_MISSING, SELFTEST_FAILED, UNTRUSTED, ReaderProtocolError,
    _json_object, _regular, _root,
)

BRIDGE = "GameArkive.Bridge"
NATIVE = (
    "AnimeStudio.ACL.DB.dll", "AnimeStudio.ACL.SR.dll", "AnimeStudio.ACL.ZZZ.dll",
    "AnimeStudio.FBXNative.dll", "AnimeStudio.Ooz.dll", "libSkiaSharp.dll",
    "Texture2DDecoderNative.dll", "x64/acl.dll",
)
VC_RUNTIME = ("vcruntime140.dll", "vcruntime140_1.dll")
MANAGED = {
    BRIDGE, "AnimeStudio", "AnimeStudio.FBXWrapper", "AnimeStudio.PInvoke", "AnimeStudio.Utility",
    "K4os.Hash.xxHash", "MessagePack", "MessagePack.Annotations", "Microsoft.NET.StringTools",
    "Newtonsoft.Json", "SharpGen.Runtime.COM", "SharpGen.Runtime", "SkiaSharp", "Texture2DDecoderWrapper",
    "Vortice.D3DCompiler", "Vortice.DirectX", "Vortice.Mathematics", "ZstdSharp",
}
LICENSES = ("LICENSE", "licenses/GameArkive.txt", "licenses/THIRD-PARTY.md")
PROFILES = dict(Normal=0, ZZZ=13, SR=11, GI=2, BH3=8, TOT=18, ArknightsEndfield=35,
                LoveAndDeepspace=43, PGR_GLB_KR=47, PGR_CN_JP_TW=48, RewindingCadence=71, AzurPromiliaCBT2=72)
ABI = {"locator": 1, "index": 2, "sidecar": "unity-cab-3", "model": 4, "motion": 1, "texture": 1, "material": 2}
FORMATS = {"model": ("fbx",), "motion": ("grm1", "fbx-animation"), "image": ("png",),
           "textures": ("png",), "export": ("fbx", "fbx-animation", "png")}
FEATURES = ("index.delta", "textures.lazy", "motion.layers", "motion.morph")
RUNTIME = {"tfm": "net9.0", "roll_forward": "Major"}


def _texture() -> bytes:
    # Unity 2019 SerializedFile v17，无类型树，单个 2×2 RGBA32 Texture2D。
    body = (struct.pack("<i", 3) + b"Ink\0" + bytes(8) + struct.pack("<5i", 2, 2, 16, 4, 1) +
            bytes(48) + struct.pack("<i", 16) + b"\x11\xaa\xee\xff" * 4)
    meta = b"2019.4.0f1\0" + struct.pack("<iBiiBh", 19, 0, 1, 28, 0, -1) + bytes(16)
    meta += struct.pack("<i", 1)
    meta += bytes(-len(meta) % 4) + struct.pack("<qIIi", 2**53 + 1, 0, len(body), 0) + bytes(9)
    offset = (len(meta) + 35) // 16 * 16
    header = struct.pack(">4I", len(meta), offset + len(body), 17, offset)
    return header + bytes(4) + meta + bytes(offset - 20 - len(meta)) + body


FIXTURES = {
    "fixtures/ink.assets": _texture(),
    "fixtures/spec.json": b'{"game_type":"Normal","rules":[{"types":["Texture2D"],"scope":"images"}]}',
    "fixtures/invalid.bin": b"\xffCABMAP\x02\x00" + bytes(5),  # 旧版本，不应静默接受
}


def _check_runtime(root: Path, version: str):
    try:
        runtime = _json_object((root / f"{BRIDGE}.runtimeconfig.json").read_bytes(), UNTRUSTED)
        config = runtime["runtimeOptions"]
        deps = _json_object((root / f"{BRIDGE}.deps.json").read_bytes(), UNTRUSTED)
        target = ".NETCoreApp,Version=v9.0"
        packages = deps["targets"][target]
        if (set(runtime) != {"runtimeOptions"} or config["tfm"] != RUNTIME["tfm"]
                or set(config) - {"tfm", "framework", "configProperties"}
                or config["framework"] != {"name": "Microsoft.NETCore.App", "version": "9.0.0"}
                or any(value is not False for value in config.get("configProperties", {}).values())
                or set(deps) - {"runtimeTarget", "compilationOptions", "targets", "libraries"}
                or deps["runtimeTarget"]["name"] != target or set(deps["targets"]) != {target}
                or set(packages) != set(deps["libraries"]) or len(packages) != len(MANAGED)
                or {key.split("/")[0] for key in packages} != MANAGED
                or f"{BRIDGE}/{version}" not in packages or "AnimeStudio/1.8.1.0" not in packages):
            raise ValueError
        for key, package in packages.items():
            module, number = key.split("/")
            if (not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}", number)
                    or any(f"{dep}/{v}" not in packages for dep, v in package.get("dependencies", {}).items())
                    or set(package) - {"dependencies", "runtime"} or set(package["runtime"]) != {module + ".dll"}
                    or set(deps["libraries"][key]) - {"type", "serviceable", "sha512"}):
                raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError, OSError) as exc:
        raise ReaderProtocolError(RUNTIME_MISSING, "内核运行时或依赖配置不兼容。") from exc


def validate_unity(handle) -> None:
    """在读取器启动前核对本宿主支持的包形态。调用方先认证包及全文件摘要。"""
    m = handle.manifest
    entries = {f"bin/{BRIDGE}.exe"}
    if handle.source == "bundled":
        entries.add(f"bin/{BRIDGE}.dll")
    if (m.kernel_id != "gamearkive.unity" or m.engine != "unity" or m.entry not in entries
            or not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", m.kernel_version)
            or any(int(n) > 65534 for n in m.kernel_version.split("."))
            or m.upstream_version != "AnimeStudioUltimate-1.8.1"):
        raise ReaderProtocolError(UNTRUSTED, "仅支持已审定的 GameArkive Unity 内核。")
    if m.runtime != RUNTIME:
        raise ReaderProtocolError(RUNTIME_MISSING, "提取内核需要兼容的 .NET 运行时。")
    if m.protocol_minor != 0 or m.supported_formats != FORMATS or m.features != FEATURES:
        raise ReaderProtocolError(PROTOCOL_MISMATCH, "内核协议、格式或功能不兼容。")
    if m.reader_abi != ABI:
        raise ReaderProtocolError(PROTOCOL_MISMATCH, "内核 ABI 不兼容，已保留当前版本和已有库。")
    binary = [*NATIVE, *VC_RUNTIME, *(s + ".dll" for s in MANAGED),
              f"{BRIDGE}.exe", f"{BRIDGE}.runtimeconfig.json", f"{BRIDGE}.deps.json"]
    expected = {*FIXTURES, *LICENSES, *("bin/" + s for s in binary)}
    if (m.licenses != LICENSES or {f["path"] for f in m.files} != expected
            or any(not f["size"] for f in m.files)):
        raise ReaderProtocolError(UNTRUSTED, "内核缺少必需组件或包含未授权文件。")
    if any((handle.root / name).read_bytes() != content for name, content in FIXTURES.items()):
        raise ReaderProtocolError(SELFTEST_FAILED, "内核合成样本与宿主不符。")
    _check_runtime(handle.root / "bin", m.kernel_version)


def _expected_map(source: Path) -> bytes:
    # BinaryWriter 的字符串长度为 7-bit 编码，目录由宿主决定。
    path = str(source).encode("utf-8")
    n = len(path)
    prefix = bytearray()
    while n >= 128:
        prefix.append(128 | (n & 127))
        n >>= 7
    prefix.append(n)
    return (b"\xffCABMAP\x03\0" + prefix + path + (struct.pack("<I", 1) + b"\x0aink.assets") * 2 + bytes(12))


def _matches(actual, expected):
    # Python 的 True == 1，不能用普通 dict 相等判断钉值样本。
    return json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True)


def _check_outputs(cwd: Path, source: Path):
    expected = {"catalog.json", "selection.txt", "Maps", "Maps/catalog.bin", "sample.grm1"}
    if {p.relative_to(cwd).as_posix() for p in cwd.rglob("*")} != expected:
        raise ValueError
    for name in expected:
        if _regular(cwd / name, directory=name == "Maps").st_size > 1 << 20:
            raise ValueError
    catalog = _json_object((cwd / "catalog.json").read_bytes(), SELFTEST_FAILED)
    record = dict(Name="Ink", Source="ink.assets", PathID="9007199254740993", Type="Texture2D",
                  Scope="images", Cab="ink.assets", Offset="0", Comps=0, Width=2, Height=2)
    state = dict(source="ink.assets", status="ok", serialized_files=1, matched=1, error="")
    expected_catalog = dict(GameType="Normal", ScanSchema=2, MeshSchema=1, source_states=[state],
                            FailedSources=[], AssetEntries=[record], AuxCabs=[])
    if (not _matches(catalog, expected_catalog)
            or (cwd / "selection.txt").read_text("utf-8") != str(source / "ink.assets")
            or (cwd / "Maps/catalog.bin").read_bytes() != _expected_map(source)):
        raise ValueError
    header = b'[{"node":"Joint","kind":"position","count":2,"channel":null}]'
    motion = (b"GRM1" + struct.pack("<I", len(header)) + header + bytes(-len(header) % 4)
              + struct.pack("<8f", 0, 0.5, 0, 0, 0, 1, -2, 3))
    if (cwd / "sample.grm1").read_bytes() != motion:
        raise ValueError


def selftest_unity(handle, *, cwd: Path, env: dict | None = None) -> dict:
    """宿主核对真实扫描、CABMap 与 GRM1 字节，不能仅看 ok。"""
    from .engine_reader import EngineReader
    from .kernel_files import reader_env

    validate_unity(handle)
    cwd = _root(cwd)
    if any(cwd.iterdir()):
        raise ReaderProtocolError(SELFTEST_FAILED, "内核自检需要空工作目录。")
    reader = EngineReader(handle, env=env if env is not None else reader_env(cwd), cwd=cwd)
    try:
        result = reader.selftest(out=cwd)
        caps = reader.last_capabilities
        if (not caps or caps["profiles"] != list(PROFILES)
                or caps.get("bindings") != {"CabMapLookup": True, "SrAnimationReader": True}
                or not _matches(result.get("profiles"), PROFILES) or result.get("native") != [*NATIVE, *VC_RUNTIME]):
            raise ValueError
        _check_outputs(cwd, handle.root / "fixtures")
    except ReaderProtocolError as exc:
        if exc.code != READER_ERROR:
            raise
        raise ReaderProtocolError(SELFTEST_FAILED, "内核自检失败，请检查原生库和样本。") from exc
    except (ValueError, KeyError, OSError) as exc:
        raise ReaderProtocolError(SELFTEST_FAILED, "内核测试结果与宿主样本不符。") from exc
    handle.verify()
    return caps
