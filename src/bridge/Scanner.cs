using AnimeStudio;
using System.Collections.Concurrent;
using System.Globalization;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;

namespace GameArkive.Bridge;

internal static class Scanner
{
    private sealed class SourceLog : ILogger
    {
        // AssetsManager 内部也可能并行；ExecutionContext 把当前源传给子任务。
        public readonly AsyncLocal<SourceErrors?> Current = new();

        public void Log(LoggerEvent level, string message)
        {
            if (level != LoggerEvent.Error) return;
            Current.Value?.Report(message);
            Console.Error.WriteLine(Program.Stdio ? "[Error] SOURCE_INCOMPLETE" : $"[Error] {message}");
        }
    }

    private sealed class SourceErrors
    {
        private string? _first;
        public string Error => _first ?? "";
        public void Report(string message)
        {
            var line = Program.Stdio ? "SOURCE_INCOMPLETE" : message.Split(['\r', '\n'], 2)[0];
            if (string.IsNullOrWhiteSpace(line)) line = "读取资源包失败。";
            Interlocked.CompareExchange(ref _first, line.Length > 512 ? line[..512] : line, null);
        }
    }

    private sealed record SourceState(string source, string status, int serialized_files, int matched, string error);

    [MethodImpl(MethodImplOptions.NoInlining)]
    public static (string Candidate, int Total, string[] Failed) BuildIndex(string[] args,
        string? profile = null, Action<string, int, int, int>? progress = null)
    {
        var sourceRoot = Path.GetFullPath(args[1]);
        var listFile = Path.GetFullPath(args[2]);
        var outputDir = Path.GetFullPath(args[3]);
        var specPath = Path.GetFullPath(args[4]);
        var existingMapBin = args.Length >= 6 && args[5] != "-" ? Path.GetFullPath(args[5]) : null;
        var removeListFile = args.Length >= 7 && args[6] != "-" ? Path.GetFullPath(args[6]) : null;

        var spec = CompiledScanSpec.LoadFromFile(specPath);
        var game = GameResolver.Resolve(spec.GameType);
        if (profile != null && GameResolver.Resolve(profile).Type != game.Type)
            throw new InvalidDataException("PROFILE_MISMATCH: 扫描规则与请求的游戏类型不一致。");
        var corePaths = spec.CoreBodyPaths.Select(UnityCrc32).ToHashSet();

        var files = File.ReadAllLines(listFile)
            .Where(s => !string.IsNullOrWhiteSpace(s))
            .Select(Path.GetFullPath)
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToArray();

        foreach (var file in files)
        {
            var rel = Path.GetRelativePath(sourceRoot, file);
            if (Path.IsPathRooted(rel) || rel == ".." || rel.StartsWith(".." + Path.DirectorySeparatorChar))
                throw new InvalidDataException($"资源文件不在游戏目录：{file}");
            if (profile != null) CabMapLookup.ResolvePath(sourceRoot, rel);
        }

        Directory.CreateDirectory(outputDir);
        Directory.SetCurrentDirectory(outputDir);
        var logger = new SourceLog();
        Logger.Default = logger;
        Logger.Flags = LoggerEvent.Error;

        var entriesBag = new ConcurrentBag<ScannedEntry>();
        var auxBag = new ConcurrentBag<AuxCabEntry>();
        var cabBag = new ConcurrentBag<ScannedCab>();
        var states = new ConcurrentBag<SourceState>();

        int total = files.Length;
        int done = 0;
        int matched = 0;
        long lastReportTick = Environment.TickCount64;
        var reportLock = new object();

        void ReportProgress(bool force)
        {
            var now = Environment.TickCount64;
            if (!force && now - Volatile.Read(ref lastReportTick) < 150) return;
            lock (reportLock)
            {
                if (!force && now - lastReportTick < 150) return;
                lastReportTick = now;
                if (progress != null)
                    progress("index", Volatile.Read(ref done), total, Volatile.Read(ref matched));
                else
                {
                    Console.WriteLine($"PROGRESS {Volatile.Read(ref done)}/{total} {Volatile.Read(ref matched)}");
                    Console.Out.Flush();
                }
            }
        }

        ReportProgress(true);

        if (total > 0)
        {
            var threads = Math.Clamp(Environment.ProcessorCount - 1, 2, 16);
            Parallel.ForEach(
                files,
                new ParallelOptions { MaxDegreeOfParallelism = threads },
                () => new AssetsManager { Game = game, Silent = false, SkipProcess = true, ResolveDependencies = false },
                (file, _, mgr) =>
                {
                    var relPath = Path.GetRelativePath(sourceRoot, file);
                    var relPosix = relPath.Replace('\\', '/');
                    var localEntries = new List<ScannedEntry>();
                    var localAux = new List<AuxCabEntry>();
                    var localCabs = new List<ScannedCab>();
                    var errors = new SourceErrors();
                    logger.Current.Value = errors;
                    try
                    {
                        // Silent=true 会关闭进程全局的 Logger.Error，不能用于逐源判断。
                        mgr.LoadFiles([file], mergeSplitAssets: false);
                        if (!mgr.assetsFileList.Any(sf => sf.m_Objects.Count != 0))
                            throw new InvalidDataException("未读取到包含对象的序列化文件。");

                        foreach (var sf in mgr.assetsFileList)
                        {
                            var deps = new List<string>(sf.m_Externals.Count);
                            var depSet = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                            foreach (var ext in sf.m_Externals)
                            {
                                if (!string.IsNullOrEmpty(ext.fileName) && depSet.Add(ext.fileName))
                                    deps.Add(ext.fileName);
                            }
                            localCabs.Add(new ScannedCab(sf.fileName, relPath, sf.offset, deps));

                            Dictionary<string, int>? auxRankInCab = null;
                            ModelMeshIndex? meshes = null;

                            foreach (var info in sf.m_Objects)
                            {
                                if (info.byteStart < 0 || info.byteStart > sf.reader.Length - info.byteSize)
                                    throw new InvalidDataException($"对象 {info.m_PathID} 超出序列化文件范围。");
                                var cid = (ClassIDType)info.classID;

                                if (cid == ClassIDType.GameObject && spec.WantGameObjects)
                                {
                                    var (name, comps) = ReadGameObjectNameAndComps(sf, info);
                                    if (string.IsNullOrEmpty(name)) continue;

                                    string? scopeTag = MatchScope(spec.GameObjectRules, "GameObject", name);
                                    if (scopeTag == null) continue;
                                    meshes ??= new ModelMeshIndex(sf, game, spec.AuxMesh);
                                    var (meshStatus, keys) = meshes.Inspect(info);

                                    localEntries.Add(new ScannedEntry(
                                        Name: name,
                                        Source: relPosix,
                                        PathID: info.m_PathID,
                                        Type: "GameObject",
                                        Scope: scopeTag,
                                        Cab: sf.fileName,
                                        Offset: sf.offset,
                                        Comps: comps,
                                        MeshStatus: meshStatus,
                                        MeshKeys: keys));
                                }
                                else if (cid == ClassIDType.AnimationClip && spec.WantAnimationClips)
                                {
                                    var name = ReadNamedObjectName(sf, info);
                                    if (string.IsNullOrEmpty(name)) continue;

                                    string? scopeTag = MatchScope(spec.AnimationClipRules, "AnimationClip", name);
                                    if (scopeTag == null) continue;

                                    var (dur, trCount, coreBones, frames) = ReadClipSignature(sf, info, game, corePaths);
                                    localEntries.Add(new ScannedEntry(
                                        Name: name,
                                        Source: relPosix,
                                        PathID: info.m_PathID,
                                        Type: "AnimationClip",
                                        Scope: scopeTag,
                                        Cab: sf.fileName,
                                        Offset: sf.offset,
                                        Comps: 0,
                                        Duration: dur,
                                        Tracks: trCount,
                                        CoreBones: coreBones,
                                        Frames: frames));
                                }
                                else if ((cid == ClassIDType.Mesh || cid == ClassIDType.Avatar) && spec.WantAuxMesh)
                                {
                                    var name = ReadNamedObjectName(sf, info);
                                    if (string.IsNullOrEmpty(name)) continue;
                                    if (cid == ClassIDType.Mesh && spec.AuxMesh.ShouldSkipLodMesh(name))
                                        continue;

                                    var key = spec.AuxMesh.ExtractKey(name);
                                    if (key != null)
                                    {
                                        int rank = cid == ClassIDType.Avatar ? 1 : (spec.AuxMesh.IsLodName(name) ? 2 : 0);
                                        auxRankInCab ??= new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
                                        if (!auxRankInCab.TryGetValue(key, out var prevRank) || rank < prevRank)
                                            auxRankInCab[key] = rank;
                                    }
                                }
                                else if ((cid == ClassIDType.Texture2D || cid == ClassIDType.Sprite) && spec.WantImages)
                                {
                                    var name = ReadNamedObjectName(sf, info);
                                    if (string.IsNullOrEmpty(name)) continue;
                                    var typeName = cid == ClassIDType.Sprite ? "Sprite" : "Texture2D";
                                    string? scopeTag = MatchScope(spec.ImageRules, typeName, name);
                                    if (scopeTag == null) continue;
                                    var (width, height) = cid == ClassIDType.Texture2D
                                        ? ReadTextureSize(sf, info, game) : ReadSpriteSize(sf, info, game);

                                    localEntries.Add(new ScannedEntry(
                                        Name: name,
                                        Source: relPosix,
                                        PathID: info.m_PathID,
                                        Type: typeName,
                                        Scope: scopeTag,
                                        Cab: sf.fileName,
                                        Offset: sf.offset,
                                        Comps: 0,
                                        Width: width,
                                        Height: height));
                                }
                            }

                            if (auxRankInCab != null)
                            {
                                foreach (var kv in auxRankInCab)
                                    localAux.Add(new AuxCabEntry(kv.Key, relPosix, sf.offset, sf.fileName, kv.Value));
                            }
                        }

                        if (errors.Error.Length == 0)
                        {
                            foreach (var c in localCabs) cabBag.Add(c);
                            foreach (var e in localEntries) entriesBag.Add(e);
                            foreach (var a in localAux) auxBag.Add(a);
                            Interlocked.Add(ref matched, localEntries.Count);
                        }
                    }
                    catch (Exception ex)
                    {
                        errors.Report(ex.Message);
                        Console.Error.WriteLine(Program.Stdio ? $"SOURCE_INCOMPLETE: {ex.GetType().Name}"
                            : $"读取失败：{relPosix}：{ex.Message}");
                    }
                    finally
                    {
                        logger.Current.Value = null;
                        int parsed = mgr.assetsFileList.Count;
                        string status = errors.Error.Length > 0
                            ? (parsed > 0 ? "partial" : "failed")
                            : (localEntries.Count > 0 ? "ok" : "ok_empty");
                        states.Add(new SourceState(relPosix, status, parsed, localEntries.Count, errors.Error));
                        mgr.Clear();
                        Interlocked.Increment(ref done);
                        ReportProgress(false);
                    }
                    return mgr;
                },
                mgr => mgr.Clear());
        }

        ReportProgress(true);
        if (progress != null) progress("saving", done, total, matched);
        else
        {
            Console.WriteLine("PHASE saving");
            Console.Out.Flush();
        }

        var results = states.OrderBy(s => s.source, StringComparer.OrdinalIgnoreCase).ToArray();
        var failed = results.Where(r => r.status is "failed" or "partial").Select(r => r.source).ToArray();
        var catalogPath = Path.Combine(outputDir, "catalog.json");
        using (var fs = File.Create(catalogPath))
        using (var writer = new Utf8JsonWriter(fs))
        {
            writer.WriteStartObject();
            writer.WriteString("GameType", game.Type.ToString());
            writer.WriteNumber("ScanSchema", 2);
            writer.WriteNumber("MeshSchema", 1);
            writer.WritePropertyName("source_states");
            JsonSerializer.Serialize(writer, results);
            writer.WritePropertyName("FailedSources");
            JsonSerializer.Serialize(writer, failed);
            writer.WriteStartArray("AssetEntries");
            foreach (var e in entriesBag)
            {
                writer.WriteStartObject();
                writer.WriteString("Name", e.Name);
                writer.WriteString("Source", e.Source);
                writer.WriteString("PathID", e.PathID.ToString(CultureInfo.InvariantCulture));
                writer.WriteString("Type", e.Type);
                writer.WriteString("Scope", e.Scope);
                writer.WriteString("Cab", e.Cab);
                writer.WriteString("Offset", e.Offset.ToString(CultureInfo.InvariantCulture));
                writer.WriteNumber("Comps", e.Comps);
                if (e.MeshStatus != null) writer.WriteString("MeshStatus", e.MeshStatus);
                if (e.MeshStatus == "separate") writer.WriteBoolean("NeedsMesh", true);
                if (e.MeshKeys is { Length: > 0 })
                {
                    writer.WriteStartArray("MeshKeys");
                    foreach (var key in e.MeshKeys) writer.WriteStringValue(key);
                    writer.WriteEndArray();
                }
                if (e.Width > 0 && e.Height > 0)
                {
                    writer.WriteNumber("Width", e.Width);
                    writer.WriteNumber("Height", e.Height);
                }
                if (e.Duration >= 0f)
                {
                    writer.WriteNumber("Duration", MathF.Round(e.Duration, 3));
                    writer.WriteNumber("Tracks", e.Tracks);
                    writer.WriteNumber("CoreBones", e.CoreBones);
                    writer.WriteNumber("Frames", e.Frames);
                }
                writer.WriteEndObject();
            }
            writer.WriteEndArray();
            writer.WriteStartArray("AuxCabs");
            foreach (var a in auxBag)
            {
                writer.WriteStartObject();
                writer.WriteString("Key", a.Key);
                writer.WriteString("Source", a.Source);
                writer.WriteString("Offset", a.Offset.ToString(CultureInfo.InvariantCulture));
                writer.WriteString("Cab", a.Cab);
                writer.WriteNumber("Rank", a.Rank);
                writer.WriteEndObject();
            }
            writer.WriteEndArray();
            writer.WriteEndObject();
        }

        var removePaths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        if (removeListFile != null && File.Exists(removeListFile))
        {
            foreach (var line in File.ReadAllLines(removeListFile))
            {
                var trimmed = line.Trim();
                if (!string.IsNullOrEmpty(trimmed))
                    removePaths.Add(trimmed.Replace('/', Path.DirectorySeparatorChar));
            }
        }
        foreach (var result in results)
        {
            var source = result.source.Replace('/', Path.DirectorySeparatorChar);
            if (result.status is "ok" or "ok_empty") removePaths.Add(source);
            else removePaths.Remove(source); // 失败优先于调用方给出的删除清单。
        }

        CabMapLookup.WriteCabMap(sourceRoot, outputDir, "catalog", existingMapBin, removePaths, cabBag);
        return (catalogPath, total, failed);
    }

    private static string? MatchScope(CompiledRule[] rules, string typeName, string assetName)
    {
        foreach (var rule in rules)
        {
            if (rule.Matches(typeName, assetName))
                return rule.Scope;
        }
        return null;
    }

    private static uint UnityCrc32(string value)
    {
        var bytes = Encoding.UTF8.GetBytes(value);
        uint crc = 0xFFFFFFFFu;
        foreach (byte b in bytes)
        {
            crc ^= b;
            for (int i = 0; i < 8; i++)
                crc = (crc & 1) != 0 ? (crc >> 1) ^ 0xEDB88320u : (crc >> 1);
        }
        return ~crc;
    }

    // 读取 AnimationClip 客观物理签名，不解压 ACL 曲线也不将缓冲区固定到 POH。
    private static (float duration, int tracks, int coreBones, int frames) ReadClipSignature(
        SerializedFile sf, ObjectInfo info, Game game, HashSet<uint> corePaths)
    {
        AnimationClip? clip = null;
        try
        {
            clip = new AnimationClip(new ObjectReader(sf.reader, sf, info, game));
        }
        catch
        {
            clip = null;
        }
        clip ??= AnimationReader.TryFallback(sf, info, game);
        if (clip == null) throw new InvalidDataException($"无法读取动画对象 {info.m_PathID}。");

        var muscle = clip.m_MuscleClip;
        float duration = muscle != null ? MathF.Max(0f, muscle.m_StopTime - muscle.m_StartTime) : 0f;

        var gbs = clip.m_ClipBindingConstant?.genericBindings;
        int tracks = 0;
        int coreBones = 0;
        if (gbs != null && gbs.Count > 0)
        {
            HashSet<uint>? hitCore = null;
            foreach (var gb in gbs)
            {
                if (gb.typeID != ClassIDType.Transform) continue;
                tracks++;
                if (corePaths.Contains(gb.path))
                {
                    hitCore ??= new HashSet<uint>();
                    hitCore.Add(gb.path);
                }
            }
            coreBones = hitCore?.Count ?? 0;
        }
        else
        {
            tracks = (clip.m_RotationCurves?.Count ?? 0)
                + (clip.m_PositionCurves?.Count ?? 0)
                + (clip.m_EulerCurves?.Count ?? 0)
                + (clip.m_ScaleCurves?.Count ?? 0);
        }

        int frames = muscle?.m_Clip?.m_DenseClip?.m_FrameCount ?? 0;
        if (frames <= 0 && duration > 0.001f)
        {
            bool hasAcl = (muscle?.m_Clip?.m_ACLClip as MHYACLClip)?.m_ClipData?.Length > 0;
            bool hasStream = (muscle?.m_Clip?.m_StreamedClip?.data?.Length ?? 0) > 2;
            bool hasLegacy = (clip.m_RotationCurves?.Count ?? 0) + (clip.m_PositionCurves?.Count ?? 0)
                + (clip.m_EulerCurves?.Count ?? 0) + (clip.m_ScaleCurves?.Count ?? 0) > 0;
            if (hasAcl || hasStream || hasLegacy)
                frames = (int)MathF.Round(duration * MathF.Max(clip.m_SampleRate, 30f)) + 1;
        }
        return (duration, tracks, coreBones, frames);
    }

    private static readonly UTF8Encoding StrictUtf8 = new(false, true);

    private static string ReadNamedObjectName(SerializedFile sf, ObjectInfo info, long start = 0)
    {
        var reader = sf.reader;
        if (start == 0) start = info.byteStart;
        long remaining = info.byteStart + info.byteSize - start;
        if (remaining < 4) throw new InvalidDataException($"对象 {info.m_PathID} 名称被截断。");
        reader.Position = start;
        int length = reader.ReadInt32();
        if (length < 0 || length > 1 << 20 || length > remaining - 4)
            throw new InvalidDataException($"对象 {info.m_PathID} 名称长度无效。");
        var bytes = reader.ReadBytes(length);
        if (bytes.Length != length) throw new EndOfStreamException();
        return StrictUtf8.GetString(bytes);
    }

    private static (int, int) ReadSpriteSize(SerializedFile sf, ObjectInfo info, Game game)
    {
        // Sprite 的逻辑矩形紧随 NamedObject 名称，图集裁剪矩形可能更小。
        var r = new ObjectReader(sf.reader, sf, info, game);
        r.Reset();
        _ = r.ReadAlignedString();
        if (r.BytesLeft() < 16) throw new InvalidDataException("Sprite 矩形被截断。");
        r.Position += 8;
        var width = r.ReadSingle();
        var height = r.ReadSingle();
        return width is > 0 and <= 65536 && height is > 0 and <= 65536
            ? ((int)MathF.Ceiling(width), (int)MathF.Ceiling(height)) : (0, 0);
    }

    private static (int, int) ReadTextureSize(SerializedFile sf, ObjectInfo info, Game game)
    {
        var texture = new Texture2D(new ObjectReader(sf.reader, sf, info, game));
        return (texture.m_Width, texture.m_Height);
    }

    private static (string name, int comps) ReadGameObjectNameAndComps(SerializedFile sf, ObjectInfo info)
    {
        var reader = sf.reader;
        reader.Position = info.byteStart;
        if (info.byteSize < 12) throw new InvalidDataException("GameObject 被截断。");
        int count = reader.ReadInt32();
        if (count < 0) throw new InvalidDataException("GameObject 组件数量无效。");
        bool isNewUnity = sf.version.Length >= 2 && (sf.version[0] > 5 || (sf.version[0] == 5 && sf.version[1] >= 5));
        int stride = isNewUnity ? 12 : 16;
        return (ReadNamedObjectName(sf, info, info.byteStart + 8 + (long)count * stride), count);
    }
}
