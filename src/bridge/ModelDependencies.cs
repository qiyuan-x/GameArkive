using AnimeStudio;
using System.Text.Json;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    private sealed record ModelLoadPlan(
        Dictionary<string, HashSet<long>> Offsets, List<string>? WholeFiles, bool AuxIncluded)
    {
        public AssetsManager Load(Game game, CabMapLookup index) =>
            index.LoadCleanOffsets(game, Offsets, WholeFiles);
    }

    private static List<(string fullPath, long offset)> ReadAuxOffsets(JsonElement req, string gameRoot, bool animOnly)
    {
        var auxOffsets = new List<(string fullPath, long offset)>();
        if (!animOnly && req.TryGetProperty("aux_cabs", out var auxEl) && auxEl.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in auxEl.EnumerateArray())
            {
                var rel = item.GetProperty("source").GetString();
                var off = item.GetProperty("offset").GetInt64();
                if (!string.IsNullOrEmpty(rel) && off >= 0)
                {
                    var full = Path.GetFullPath(Path.Combine(gameRoot, rel));
                    if (File.Exists(full)) auxOffsets.Add((full, off));
                }
            }
        }
        return auxOffsets;
    }

    private sealed record ClipRef(string SourcePath, long PathId, long Offset);

    // FBX 和后台补图必须使用同一套依赖发现和整包回退规则。
    private static ModelLoadPlan DiscoverModel(Game game, CabMapLookup cabIndex, string modelPath, long modelId,
        long modelOffset, List<(string fullPath, long offset)> auxOffsets, bool animOnly = false,
        string? clipPath = null, long? clipId = null, long clipOffset = -1,
        string? baseClipPath = null, long? baseClipId = null, long baseClipOffset = -1,
        List<ClipRef>? extraClips = null, bool includeShapes = false)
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
        AssetsManager probeMgr = !usedWholeFileFallback
            ? cabIndex.LoadCleanOffsets(game, finalOffsets)
            : cabIndex.LoadCleanWholeFiles(game, fallbackFiles.ToArray());

        var probedCabs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var queuedFinalCabs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var nextProbeCabs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        bool hasMissingMeshOrAvatar = false;
        bool hasLodNode = false;

        try
        {
            var probeModel = Find<GameObject>(probeMgr, modelPath, modelId);
            AnimationClip? probeClip = clipPath != null && clipId.HasValue
                ? AnimationReader.TryFindOrReadClip(probeMgr, clipPath, clipId.Value)
                : null;

            var missingClip = clipId.HasValue && probeClip == null;
            var missingBase = baseClipId.HasValue && baseClipPath != null &&
                !probeMgr.assetsFileList.Any(f => f.m_Objects.Any(o =>
                    o.m_PathID == baseClipId.Value && (ClassIDType)o.classID == ClassIDType.AnimationClip));
            var missingExtra = extraClips != null && extraClips.Any(ec =>
                !probeMgr.assetsFileList.Any(f => f.m_Objects.Any(o =>
                    o.m_PathID == ec.PathId && (ClassIDType)o.classID == ClassIDType.AnimationClip)));
            if (!usedWholeFileFallback && (probeModel == null || missingClip || missingBase || missingExtra))
            {
                probeMgr.Clear();
                probeMgr = cabIndex.LoadCleanWholeFiles(game, fallbackFiles.ToArray());
                usedWholeFileFallback = true;
                probeModel = Find<GameObject>(probeMgr, modelPath, modelId);
                if (clipPath != null && clipId.HasValue)
                    probeClip = AnimationReader.TryFindOrReadClip(probeMgr, clipPath, clipId.Value);
            }

            if (probeModel == null)
                throw new InvalidOperationException(WithLoggerHint("资源包中未找到选定模型。"));
            if (clipId.HasValue && probeClip == null)
            {
                bool hasClip = probeMgr.assetsFileList.Any(sf =>
                    sf.m_Objects.Any(oi => oi.m_PathID == clipId.Value && (ClassIDType)oi.classID == ClassIDType.AnimationClip));
                throw new InvalidOperationException(WithLoggerHint(hasClip
                    ? "底层读取器暂不支持该版本的骨骼动画格式。"
                    : "资源包中未找到选定动作。"));
            }

            foreach (var sf in probeMgr.assetsFileList)
            {
                if (!string.IsNullOrWhiteSpace(sf.fileName))
                {
                    probedCabs.Add(sf.fileName);
                    queuedFinalCabs.Add(sf.fileName);
                }
            }

            void QueueFinalOnly(string cab, bool isMeshOrAvatar = false)
            {
                if (string.IsNullOrWhiteSpace(cab)) return;
                if (!queuedFinalCabs.Add(cab)) return;
                if (cabIndex.TryResolveCab(cab, out var recs))
                    AddOffset(finalOffsets, recs[0].fullPath, recs[0].offset);
                else if (isMeshOrAvatar)
                    hasMissingMeshOrAvatar = true;
            }

            void QueueProbeAndFinal(string cab)
            {
                if (string.IsNullOrWhiteSpace(cab)) return;
                QueueFinalOnly(cab);
                if (!probedCabs.Contains(cab))
                    nextProbeCabs.Add(cab);
            }

            void InspectMaterialTextures(Material mat)
            {
                if (mat.m_SavedProperties?.m_TexEnvs == null) return;
                foreach (var te in mat.m_SavedProperties.m_TexEnvs)
                {
                    var texCab = ExternalCab(mat.assetsFile, te.Value.m_Texture);
                    if (!string.IsNullOrEmpty(texCab)) QueueFinalOnly(texCab);
                }
            }

            void WalkDiscovery(GameObject go, HashSet<GameObject> visited)
            {
                if (!visited.Add(go)) return;
                if (LodPathRe.IsMatch(go.m_Name ?? "")) hasLodNode = true;

                foreach (var comp in go.m_Components)
                {
                    var compCab = ExternalCab(go.assetsFile, comp);
                    if (!string.IsNullOrEmpty(compCab))
                    {
                        QueueProbeAndFinal(compCab);
                        continue;
                    }
                    if (!comp.TryGet(out var obj)) continue;

                    if (obj is Transform tr)
                    {
                        foreach (var childPtr in tr.m_Children)
                        {
                            var childCab = ExternalCab(tr.assetsFile, childPtr);
                            if (!string.IsNullOrEmpty(childCab))
                            {
                                QueueProbeAndFinal(childCab);
                                continue;
                            }
                            if (!childPtr.TryGet(out Transform childTr)) continue;
                            var goCab = ExternalCab(childTr.assetsFile, childTr.m_GameObject);
                            if (!string.IsNullOrEmpty(goCab))
                            {
                                QueueProbeAndFinal(goCab);
                                continue;
                            }
                            if (childTr.m_GameObject.TryGet(out var childGo) && childGo != null)
                                WalkDiscovery(childGo, visited);
                        }
                    }
                    else if (obj is SkinnedMeshRenderer smr)
                    {
                        // 表情名称来自蒙皮网格，预览轨道不需要加载材质或贴图。
                        if ((!animOnly || includeShapes) && smr.m_Mesh != null && smr.m_Mesh.m_PathID != 0)
                        {
                            var mc = ExternalCab(smr.assetsFile, smr.m_Mesh);
                            if (!string.IsNullOrEmpty(mc)) QueueFinalOnly(mc, isMeshOrAvatar: true);
                            else if (!smr.m_Mesh.TryGet(out _)) hasMissingMeshOrAvatar = true;
                        }
                        if (!animOnly)
                        {
                            foreach (var mp in smr.m_Materials)
                            {
                                if (mp == null || mp.m_PathID == 0) continue;
                                var matCab = ExternalCab(smr.assetsFile, mp);
                                if (!string.IsNullOrEmpty(matCab)) QueueProbeAndFinal(matCab);
                                else if (mp.TryGet(out var localMat) && localMat != null) InspectMaterialTextures(localMat);
                            }
                        }
                        if (smr.m_RootBone != null && smr.m_RootBone.m_PathID != 0)
                        {
                            var rc = ExternalCab(smr.assetsFile, smr.m_RootBone);
                            if (!string.IsNullOrEmpty(rc)) QueueFinalOnly(rc);
                        }
                        if (smr.m_Bones != null)
                        {
                            foreach (var bp in smr.m_Bones)
                            {
                                if (bp == null || bp.m_PathID == 0) continue;
                                var bc = ExternalCab(smr.assetsFile, bp);
                                if (!string.IsNullOrEmpty(bc)) QueueFinalOnly(bc);
                            }
                        }
                    }
                    else if (obj is MeshFilter mf)
                    {
                        if (!animOnly && mf.m_Mesh != null && mf.m_Mesh.m_PathID != 0)
                        {
                            var mc = ExternalCab(mf.assetsFile, mf.m_Mesh);
                            if (!string.IsNullOrEmpty(mc)) QueueFinalOnly(mc, isMeshOrAvatar: true);
                            else if (!mf.m_Mesh.TryGet(out _)) hasMissingMeshOrAvatar = true;
                        }
                    }
                    else if (obj is MeshRenderer mr)
                    {
                        if (!animOnly)
                        {
                            foreach (var mp in mr.m_Materials)
                            {
                                if (mp == null || mp.m_PathID == 0) continue;
                                var matCab = ExternalCab(mr.assetsFile, mp);
                                if (!string.IsNullOrEmpty(matCab)) QueueProbeAndFinal(matCab);
                                else if (mp.TryGet(out var localMat) && localMat != null) InspectMaterialTextures(localMat);
                            }
                        }
                    }
                    else if (obj is Animator anim)
                    {
                        if (anim.m_Avatar != null && anim.m_Avatar.m_PathID != 0)
                        {
                            var ac = ExternalCab(anim.assetsFile, anim.m_Avatar);
                            if (!string.IsNullOrEmpty(ac)) QueueFinalOnly(ac, isMeshOrAvatar: true);
                            else if (!anim.m_Avatar.TryGet(out _)) hasMissingMeshOrAvatar = true;
                        }
                    }
                }
            }

            // Hop 0: 扫描主模型子树
            WalkDiscovery(probeModel, new HashSet<GameObject>());

            // Hop 1..3: 仅用轻量独立 AssetsManager 探测外部 Material 与子预制体 CAB（不加载 Mesh/Texture2D）
            for (int hop = 0; hop < 3 && nextProbeCabs.Count > 0; hop++)
            {
                var batchEntries = new List<(string fullPath, long offset)>();
                foreach (var cab in nextProbeCabs)
                {
                    probedCabs.Add(cab);
                    if (cabIndex.TryResolveCab(cab, out var recs))
                        batchEntries.Add(recs[0]);
                }
                nextProbeCabs.Clear();
                if (batchEntries.Count == 0) break;

                probeMgr.Clear();
                probeMgr = cabIndex.LoadCleanOffsets(game, batchEntries);

                if (!animOnly)
                {
                    foreach (var mat in probeMgr.assetsFileList.SelectMany(f => f.Objects).OfType<Material>())
                        InspectMaterialTextures(mat);
                }

                var subVisited = new HashSet<GameObject>();
                foreach (var subGo in probeMgr.assetsFileList.SelectMany(f => f.Objects).OfType<GameObject>())
                {
                    // 只对有渲染/子节点组件的外部预制体继续向下发现
                    if (subGo.m_Components.Count > 1)
                        WalkDiscovery(subGo, subVisited);
                }
            }
        }
        finally
        {
            probeMgr.Clear();
        }

        // 若是 ZZZ 等含分离高精网格的游戏，且主模型存在未解析网格或低模代理，则在唯一一次干净加载中直接并入 aux_cabs
        bool auxIncluded = false;
        if (auxOffsets.Count > 0 && (hasMissingMeshOrAvatar || hasLodNode))
        {
            foreach (var (fp, off) in auxOffsets) AddOffset(finalOffsets, fp, off);
            auxIncluded = true;
        }
        return new ModelLoadPlan(finalOffsets, usedWholeFileFallback ? fallbackFiles : null, auxIncluded);
    }
}
