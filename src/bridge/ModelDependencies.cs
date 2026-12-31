using AnimeStudio;
using System.Diagnostics;
using System.Text.Json;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    private const int MaxDependencyCabs = 512;
    private const int MaxDependencyDepth = 12;
    private const int MaxDiscoveryMilliseconds = 15000;

    private sealed class ModelLoadPlan(
        Dictionary<string, HashSet<long>> offsets, List<string>? wholeFiles, int cabCount, string? truncated)
    {
        public bool AuxIncluded { get; private set; }
        public string? Limit { get; private set; } = truncated;

        public void IncludeAux(List<(string fullPath, long offset)> aux)
        {
            if (AuxIncluded) return;
            AuxIncluded = true;
            int remaining = MaxDependencyCabs - cabCount;
            foreach (var (path, offset) in aux)
            {
                if (offsets.TryGetValue(path, out var existing) && existing.Contains(offset)) continue;
                if (remaining-- <= 0) { Limit ??= "cab_count"; break; }
                AddOffset(offsets, path, offset);
            }
        }

        public string? Truncation(JsonElement request) =>
            Limit ?? (AuxIncluded && request.TryGetProperty("aux_truncated", out var cut) && cut.ValueKind == JsonValueKind.True
                ? "aux_count" : null);

        public AssetsManager Load(Game game, CabMapLookup index) =>
            index.LoadCleanOffsets(game, offsets, wholeFiles);
    }

    private static List<(string fullPath, long offset)> ReadAuxOffsets(JsonElement req, string gameRoot, bool animOnly, CabMapLookup index)
    {
        var auxOffsets = new List<(string fullPath, long offset)>();
        if (!animOnly && req.TryGetProperty("aux_cabs", out var auxEl) && auxEl.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in auxEl.EnumerateArray())
            {
                var rel = item.GetProperty("source").GetString();
                var off = ReadInt64(item.GetProperty("offset"));
                if (!string.IsNullOrEmpty(rel) && off >= 0)
                {
                    var full = Path.GetFullPath(Path.Combine(gameRoot, rel));
                    if (File.Exists(full)) auxOffsets.Add((full, off));
                    else index.RecordMissing(full);
                }
            }
        }
        return auxOffsets;
    }

    private sealed record ClipRef(string SourcePath, long PathId, long Offset, string Cab);

    // FBX 和后台补图必须使用同一套依赖发现和整包回退规则。
    private static ModelLoadPlan DiscoverModel(Game game, CabMapLookup cabIndex, string modelPath, long modelId,
        long modelOffset, List<(string fullPath, long offset)> auxOffsets, string modelCab, bool animOnly = false,
        string? clipPath = null, long? clipId = null, long clipOffset = -1,
        string? baseClipPath = null, long? baseClipId = null, long baseClipOffset = -1,
        List<ClipRef>? extraClips = null, bool includeShapes = false, string clipCab = "", string baseCab = "",
        bool skipExternalShaders = false)
    {
        var finalOffsets = new Dictionary<string, HashSet<long>>(StringComparer.OrdinalIgnoreCase);

        if (modelOffset >= 0) AddOffset(finalOffsets, modelPath, modelOffset);
        if (clipPath != null && clipOffset >= 0) AddOffset(finalOffsets, clipPath, clipOffset);
        if (baseClipPath != null && baseClipOffset >= 0) AddOffset(finalOffsets, baseClipPath, baseClipOffset);
        if (extraClips != null)
        {
            foreach (var ec in extraClips)
                if (ec.Offset >= 0) AddOffset(finalOffsets, ec.SourcePath, ec.Offset);
        }

        var fallbackFiles = new List<string> { modelPath };
        if (clipPath != null) fallbackFiles.Add(clipPath);
        if (baseClipPath != null) fallbackFiles.Add(baseClipPath);
        if (extraClips != null)
        {
            foreach (var ec in extraClips)
                fallbackFiles.Add(ec.SourcePath);
        }

        bool usedWholeFileFallback = modelOffset < 0 || (clipPath != null && clipOffset < 0)
            || (baseClipPath != null && baseClipOffset < 0)
            || (extraClips != null && extraClips.Any(ec => ec.Offset < 0));
        var clock = Stopwatch.StartNew();
        AssetsManager probeMgr = !usedWholeFileFallback
            ? cabIndex.LoadCleanOffsets(game, finalOffsets)
            : cabIndex.LoadCleanWholeFiles(game, fallbackFiles.ToArray());

        int cabCount = 0;
        string? truncated = null;
        bool hasMissingMeshOrAvatar = false, hasLodNode = false;
        try
        {
            bool HasClip(string source, long id, string cab) => probeMgr.assetsFileList.Any(f =>
                CabMapLookup.Matches(f, source, cab) && f.m_Objects.Any(o =>
                    o.m_PathID == id && (ClassIDType)o.classID == ClassIDType.AnimationClip));
            var probeModel = Find<GameObject>(probeMgr, modelPath, modelId, modelCab);
            if (!usedWholeFileFallback && (probeModel == null ||
                (clipId.HasValue && !HasClip(clipPath!, clipId.Value, clipCab)) ||
                (baseClipId.HasValue && !HasClip(baseClipPath!, baseClipId.Value, baseCab)) ||
                extraClips?.Any(ec => !HasClip(ec.SourcePath, ec.PathId, ec.Cab)) == true))
            {
                probeMgr.Clear();
                probeMgr = cabIndex.LoadCleanWholeFiles(game, fallbackFiles.ToArray());
                usedWholeFileFallback = true;
                probeModel = Find<GameObject>(probeMgr, modelPath, modelId, modelCab);
            }
            if (probeModel == null)
                throw new InvalidOperationException(WithLoggerHint("资源包中未找到选定模型。"));
            if (clipId.HasValue && !HasClip(clipPath!, clipId.Value, clipCab))
                throw new InvalidOperationException(WithLoggerHint("资源包中未找到选定动作。"));

            // 同层合并加载；只遍历指针实际引用的对象，不把依赖包中的其他预制体引入模型。
            var locations = new Dictionary<string, (string fullPath, long offset)>(StringComparer.OrdinalIgnoreCase);
            foreach (var file in probeMgr.assetsFileList)
                locations.TryAdd(file.fileName, (file.originalPath, file.offset));
            if (locations.Count > MaxDependencyCabs) truncated = "cab_count";
            var seen = new HashSet<(string, long)>();
            var pending = new Queue<(string cab, long id, Type type, int depth)>();
            var local = new Queue<AnimeStudio.Object>();
            int depth = 0;
            local.Enqueue(probeModel);

            bool TimedOut()
            {
                if (clock.ElapsedMilliseconds < MaxDiscoveryMilliseconds) return false;
                truncated = "time";
                return true;
            }

            void Follow<T>(SerializedFile owner, PPtr<T>? ptr, bool inspect = false, bool mesh = false)
                where T : AnimeStudio.Object
            {
                if (ptr == null || ptr.m_PathID == 0 || TimedOut()) return;
                if (ptr.m_FileID == 0)
                {
                    if (inspect && ptr.TryGet(out var target)) local.Enqueue(target);
                    else if (mesh && !ptr.TryGet(out _)) hasMissingMeshOrAvatar = true;
                    return;
                }
                var cab = ExternalCab(owner, ptr);
                if (string.IsNullOrEmpty(cab)) return;
                if (!locations.ContainsKey(cab))
                {
                    if (depth >= MaxDependencyDepth) { truncated ??= "depth"; return; }
                    if (locations.Count >= MaxDependencyCabs) { truncated ??= "cab_count"; return; }
                    if (!cabIndex.TryResolveObject(game, cab, ptr.m_PathID, typeof(T), out var loc))
                    {
                        if (mesh) hasMissingMeshOrAvatar = true;
                        return;
                    }
                    locations[cab] = loc;
                    AddOffset(finalOffsets, loc.fullPath, loc.offset);
                }
                if (!inspect || seen.Contains((cab, ptr.m_PathID))) return;
                if (ptr.TryGet(out var loaded)) local.Enqueue(loaded);
                else if (depth >= MaxDependencyDepth) truncated ??= "depth";
                else pending.Enqueue((cab, ptr.m_PathID, typeof(T), depth + 1));
            }

            void Inspect(AnimeStudio.Object obj)
            {
                var file = obj.assetsFile;
                if (!seen.Add((file.fileName, obj.m_PathID))) return;
                switch (obj)
                {
                    case GameObject go:
                        if (LodPathRe.IsMatch(go.m_Name ?? "")) hasLodNode = true;
                        foreach (var component in go.m_Components) Follow(file, component, inspect: true);
                        break;
                    case Transform tr:
                        Follow(file, tr.m_GameObject, inspect: true);
                        foreach (var child in tr.m_Children) Follow(file, child, inspect: true);
                        break;
                    case Renderer renderer:
                        if (renderer is SkinnedMeshRenderer skin)
                        {
                            if (!animOnly || includeShapes) Follow(file, skin.m_Mesh, mesh: true);
                            Follow(file, skin.m_RootBone);
                            if (skin.m_Bones != null)
                                foreach (var bone in skin.m_Bones) Follow(file, bone);
                        }
                        // SR 面部模板材质可能位于共享程序包，改由 BindSrArt 按对象读取。
                        if (!animOnly && !SrMask(game, renderer))
                            foreach (var mat in renderer.m_Materials) Follow(file, mat, inspect: true);
                        break;
                    case MeshFilter filter when !animOnly:
                        Follow(file, filter.m_Mesh, mesh: true);
                        break;
                    case Animator animator:
                        Follow(file, animator.m_Avatar, mesh: true);
                        break;
                    case Material mat when !animOnly:
                        if (!skipExternalShaders) Follow(file, mat.m_Shader);
                        if (mat.m_SavedProperties?.m_TexEnvs != null)
                            foreach (var env in mat.m_SavedProperties.m_TexEnvs) Follow(file, env.Value.m_Texture);
                        break;
                }
            }

            while (!TimedOut())
            {
                while (local.TryDequeue(out var obj) && !TimedOut()) Inspect(obj);
                if (pending.Count == 0 || TimedOut()) break;
                depth = pending.Peek().depth;
                var batch = new Dictionary<(string cab, long id), Type>();
                while (pending.TryPeek(out var target) && target.depth == depth)
                {
                    pending.Dequeue();
                    if (!seen.Contains((target.cab, target.id))) batch[(target.cab, target.id)] = target.type;
                }
                if (batch.Count == 0) continue;
                probeMgr.Clear();
                probeMgr = cabIndex.LoadCleanOffsets(game, batch.Keys.Select(k => locations[k.cab]).Distinct());
                foreach (var file in probeMgr.assetsFileList)
                {
                    foreach (var obj in file.Objects)
                        if (batch.TryGetValue((file.fileName, obj.m_PathID), out var type) && type.IsInstanceOfType(obj))
                            local.Enqueue(obj);
                }
            }
            cabCount = locations.Count;
        }
        finally { probeMgr.Clear(); }

        var plan = new ModelLoadPlan(finalOffsets, usedWholeFileFallback ? fallbackFiles : null, cabCount, truncated);
        if (auxOffsets.Count > 0 && (hasMissingMeshOrAvatar || hasLodNode))
            plan.IncludeAux(auxOffsets);
        return plan;
    }
}
