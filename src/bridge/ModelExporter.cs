using AnimeStudio;
using SkiaSharp;
using System.Globalization;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    private static readonly Regex LodPathRe = new(
        @"_LOD[1-9](?:$|_)",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

    private static void AddOffset(Dictionary<string, HashSet<long>> dict, string fullPath, long offset)
    {
        if (offset < 0 || string.IsNullOrWhiteSpace(fullPath)) return;
        var norm = Path.GetFullPath(fullPath);
        if (!File.Exists(norm)) return;
        if (!dict.TryGetValue(norm, out var set))
            dict[norm] = set = new HashSet<long>();
        set.Add(offset);
    }

    private static object HandleExportFbx(JsonElement req, string gameRoot, Game game, CabMapLookup cabIndex)
    {
        var modelRel = req.GetProperty("model_source").GetString()!;
        var modelCab = ReadOptionalString(req, "model_cab");
        var modelPath = Path.GetFullPath(Path.Combine(gameRoot, modelRel));
        var modelId = long.Parse(req.GetProperty("model_id").GetString()!, CultureInfo.InvariantCulture);
        var modelOffset = req.TryGetProperty("model_offset", out var mo) ? mo.GetInt64() : -1L;

        var clipCab = ReadOptionalString(req, "clip_cab");
        var baseCab = ReadOptionalString(req, "base_clip_cab");
        var requiredBasePaths = ReadNames(req, "required_base_paths");
        string? clipPath = null;
        long? clipId = null;
        long clipOffset = -1L;
        if (req.TryGetProperty("clip_source", out var cs) && cs.ValueKind == JsonValueKind.String && !string.IsNullOrEmpty(cs.GetString()))
        {
            clipPath = Path.GetFullPath(Path.Combine(gameRoot, cs.GetString()!));
            clipId = long.Parse(req.GetProperty("clip_id").GetString()!, CultureInfo.InvariantCulture);
            clipOffset = req.TryGetProperty("clip_offset", out var co) ? co.GetInt64() : -1L;
        }

        string? baseClipPath = null;
        long? baseClipId = null;
        long baseClipOffset = -1L;
        if (req.TryGetProperty("base_clip_source", out var bcs) && bcs.ValueKind == JsonValueKind.String && !string.IsNullOrEmpty(bcs.GetString()))
        {
            baseClipPath = Path.GetFullPath(Path.Combine(gameRoot, bcs.GetString()!));
            baseClipId = long.Parse(req.GetProperty("base_clip_id").GetString()!, CultureInfo.InvariantCulture);
            baseClipOffset = req.TryGetProperty("base_clip_offset", out var bco) ? bco.GetInt64() : -1L;
        }

        var extraClipRefs = new List<ClipRef>();
        if (req.TryGetProperty("extra_clips", out var ecEl) && ecEl.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in ecEl.EnumerateArray())
            {
                var srcRel = item.TryGetProperty("source", out var sEl) ? sEl.GetString() : null;
                var idStr = item.TryGetProperty("id", out var iEl) ? iEl.GetString() : null;
                if (string.IsNullOrWhiteSpace(srcRel) || string.IsNullOrWhiteSpace(idStr)) continue;
                var fullSrc = Path.GetFullPath(Path.Combine(gameRoot, srcRel));
                if (!File.Exists(fullSrc)) { cabIndex.RecordMissing(fullSrc); continue; }
                var eid = long.Parse(idStr, CultureInfo.InvariantCulture);
                var eoff = item.TryGetProperty("offset", out var oEl) ? oEl.GetInt64() : -1L;
                extraClipRefs.Add(new ClipRef(fullSrc, eid, eoff, ReadOptionalString(item, "cab")));
            }
        }

        var outputFbx = Path.GetFullPath(req.GetProperty("output").GetString()!);
        var outDir = Path.GetDirectoryName(outputFbx)!;
        var animOnly = req.TryGetProperty("anim_only", out var ao) && ao.GetBoolean();
        var motionOnly = animOnly && req.TryGetProperty("motion_only", out var motionFlag) && motionFlag.GetBoolean();
        var includeShapes = motionOnly && req.TryGetProperty("include_expressions", out var ie) && ie.GetBoolean();
        var allTextures = req.TryGetProperty("all_textures", out var at) && at.GetBoolean();
        var lowPriority = req.TryGetProperty("low_priority", out var lp) && lp.GetBoolean();
        var maxDop = lowPriority
            ? Math.Clamp(Environment.ProcessorCount / 4, 1, 4)
            : Math.Max(2, Environment.ProcessorCount);
        var rebase = req.TryGetProperty("rebase", out var rb) && rb.GetBoolean();
        var rebaseBone = ReadOptionalString(req, "rebase_bone");

        var auxOffsets = ReadAuxOffsets(req, gameRoot, animOnly && !includeShapes, cabIndex);

        var sw = System.Diagnostics.Stopwatch.StartNew();
        long tIndex = 0, tDeps = 0, tConvert = 0, tTex = 0, tFbx = 0;

        EmitProgress("读取模型…", 12);
        cabIndex.EnsureLoaded();
        Directory.CreateDirectory(outDir);
        tIndex = sw.ElapsedMilliseconds;

        // ==================== 阶段 1：轻量元数据依赖发现 ====================
        EmitProgress("读取模型…", 22);
        var plan = DiscoverModel(game, cabIndex, modelPath, modelId, modelOffset, auxOffsets, modelCab, animOnly,
            clipPath, clipId, clipOffset, baseClipPath, baseClipId, baseClipOffset, extraClipRefs, includeShapes, clipCab, baseCab,
            skipExternalShaders: SkipShaderPrograms(game, req));

        // 上次预览已经解析出分离表情网格，直接随骨架加载，避免先做一次无网格的转换。
        if (includeShapes && req.TryGetProperty("known_shapes", out var known) && known.GetBoolean())
        {
            plan.IncludeAux(auxOffsets);
        }

        // ==================== 阶段 2：单次干净原生 LoadFiles + 导出 ====================
        EmitProgress(animOnly ? "加载动作…" : "加载模型…", 38);

        bool staticMesh = clipId == null && req.TryGetProperty("static_mesh", out var sm) && sm.GetBoolean();

        // 读取器只记录适配器请求的槽位，不解释材质用途，不阻塞首帧去解码数据图。
        var diffuse = new DiffusePolicy(req);
        var report = new ExportReport(cabIndex, plan.Truncation(req));

        ModelConverter ConvertSceneWithParallelTextures(
            AssetsManager curMgr,
            GameObject curModel,
            AnimationClip? curClip,
            AnimationClip? curBaseClip,
            List<AnimationClip> curExtraClips,
            bool skipMats,
            bool wantAllTextures,
            string targetDir,
            int degreeOfParallelism)
        {
            report = new ExportReport(cabIndex, plan.Truncation(req));
            var clipList = PrepareMotionClips(curMgr, curClip, curBaseClip, curExtraClips,
                baseClipId, requiredBasePaths, report);

            if (skipMats)
            {
                var scAnim = new ModelConverter(curModel, new ModelConverter.Options
                {
                    game = curMgr.Game,
                    imageFormat = ImageFormat.Png,
                    collectAnimations = false,
                    exportAnimations = curClip != null,
                    exportMaterials = false,
                    uvs = Enumerable.Range(0, 8).ToDictionary(i => $"UV{i}", i => (i < 2, i)),
                    materials = new(),
                    texs = new()
                }, clipList);
                if (clipList.Length > 1) MergeExtraAnimationTracks(scAnim, baseClipId, requiredBasePaths);
                return scAnim;
            }

            // 1) 提前收集模型子树使用的全部材质并备份 m_TexEnvs；
            //    在 ModelConverter 构造期间临时清空 m_TexEnvs，跳过其单线程同步 ConvertToStream 转图，
            //    同时完整保留原生 Mesh、Material 与 Submesh->Material 绑定。
            report.ReadMaterials(curModel, req, game);
            var usedMats = report.Resolved;
            var savedTexEnvs = new List<(Material mat, List<KeyValuePair<string, UnityTexEnv>> envs)>(usedMats.Count);
            var matByName = new Dictionary<string, Material>(StringComparer.Ordinal);
            foreach (var mat in usedMats)
            {
                if (!string.IsNullOrEmpty(mat.m_Name))
                    matByName.TryAdd(mat.m_Name, mat);
                if (mat.m_SavedProperties?.m_TexEnvs != null)
                {
                    savedTexEnvs.Add((mat, mat.m_SavedProperties.m_TexEnvs));
                    mat.m_SavedProperties.m_TexEnvs = new List<KeyValuePair<string, UnityTexEnv>>();
                }
            }

            ModelConverter sc;
            // 静态道具没有动画需求。部分预制体保留优化后的 Animator，却不包含可用的 Avatar。
            var animator = curModel.m_Animator;
            try
            {
                if (staticMesh && animator is { m_HasTransformHierarchy: false } &&
                    (animator.m_Avatar == null || !animator.m_Avatar.TryGet(out _)))
                    curModel.m_Animator = null;
                sc = new ModelConverter(curModel, new ModelConverter.Options
                {
                    game = curMgr.Game,
                    imageFormat = ImageFormat.Png,
                    collectAnimations = false,
                    exportAnimations = curClip != null,
                    exportMaterials = true,
                    uvs = Enumerable.Range(0, 8).ToDictionary(i => $"UV{i}", i => (i < 2, i)),
                    materials = new(),
                    texs = new()
                }, clipList);
                if (clipList.Length > 1) MergeExtraAnimationTracks(sc, baseClipId, requiredBasePaths);
            }
            finally
            {
                curModel.m_Animator = animator;
                foreach (var (mat, envs) in savedTexEnvs)
                    mat.m_SavedProperties.m_TexEnvs = envs;
            }

            var (texturesToDecode, usedTexNames) = BindMaterialTextures(sc, matByName, diffuse, report, wantAllTextures);
            DecodeTextures(sc, texturesToDecode, usedTexNames, targetDir, degreeOfParallelism);
            return sc;
        }

        static bool IsLodOnlyScene(ModelConverter? sc)
        {
            if (sc == null || sc.MeshList.Count == 0) return true;
            return sc.MeshList.All(m => LodPathRe.IsMatch(m.Path ?? ""));
        }

        AssetsManager finalMgr = plan.Load(game, cabIndex);
        try
        {
            tDeps = sw.ElapsedMilliseconds;
            EmitProgress(animOnly ? "加载动作…" : "加载模型…", 54);

            var model = Find<GameObject>(finalMgr, modelPath, modelId, modelCab)
                ?? throw new InvalidOperationException(WithLoggerHint("资源包中未找到选定模型。"));
            AnimationClip? clip = clipPath != null && clipId.HasValue
                ? AnimationReader.TryFindOrReadClip(finalMgr, clipPath, clipId.Value, clipCab)
                : null;
            if (clipPath != null && clipId.HasValue && clip == null)
            {
                report.Binding = "no_tracks";
                return report.Failure(WithLoggerHint("选定动作反序列化失败，请检查动画格式。"));
            }
            AnimationClip? baseClip = baseClipPath != null && baseClipId.HasValue
                ? AnimationReader.TryFindOrReadClip(finalMgr, baseClipPath, baseClipId.Value, baseCab)
                : null;
            List<AnimationClip> ResolveExtraClips(AssetsManager mgr)
            {
                var list = new List<AnimationClip>();
                foreach (var ec in extraClipRefs)
                {
                    var found = AnimationReader.TryFindOrReadClip(mgr, ec.SourcePath, ec.PathId, ec.Cab);
                    if (found != null) list.Add(found);
                }
                return list;
            }
            var extraClips = ResolveExtraClips(finalMgr);

            ModelConverter? scene = null;
            Exception? lastErr = null;
            try
            {
                scene = ConvertSceneWithParallelTextures(finalMgr, model, clip, baseClip, extraClips, animOnly, allTextures, outDir, maxDop);
            }
            catch (Exception ex)
            {
                lastErr = ex;
                scene = null;
            }

            // 兜底：若初次转换无网格或仍为纯低模，且尚未并入 aux_cabs，则补齐 aux_cabs 后单次干净重载
            if ((!animOnly || includeShapes) && !plan.AuxIncluded && auxOffsets.Count > 0 && (scene == null || scene.MeshList.Count == 0 || IsLodOnlyScene(scene)))
            {
                EmitProgress("加载模型…", 60);
                plan.IncludeAux(auxOffsets);
                finalMgr.Clear();
                finalMgr = plan.Load(game, cabIndex);
                model = Find<GameObject>(finalMgr, modelPath, modelId, modelCab)
                    ?? throw new InvalidOperationException(WithLoggerHint("资源包中未找到选定模型。"));
                clip = clipPath != null && clipId.HasValue
                    ? AnimationReader.TryFindOrReadClip(finalMgr, clipPath, clipId.Value, clipCab)
                    : null;
                baseClip = baseClipPath != null && baseClipId.HasValue
                    ? AnimationReader.TryFindOrReadClip(finalMgr, baseClipPath, baseClipId.Value, baseCab)
                    : null;
                extraClips = ResolveExtraClips(finalMgr);
                if (clipId.HasValue && clip == null)
                    throw new InvalidOperationException(WithLoggerHint("补全网格后未找到选定动作。"));
                try
                {
                    scene = ConvertSceneWithParallelTextures(finalMgr, model, clip, baseClip, extraClips, animOnly, allTextures, outDir, maxDop);
                    lastErr = null;
                }
                catch (Exception ex2)
                {
                    lastErr = ex2;
                    scene = null;
                }
            }

            if (scene == null)
            {
                if (clip != null && report.Binding != "missing_base_clip") report.Binding = "no_tracks";
                return report.Failure(lastErr?.Message ?? WithLoggerHint("该模型条目没有可导出的网格，请切换其他外观。"));
            }
            tConvert = sw.ElapsedMilliseconds;

            if (!animOnly && scene.MeshList.Count > 0 && scene.MeshList.Any(m => !LodPathRe.IsMatch(m.Path ?? "")))
                scene.MeshList.RemoveAll(m => LodPathRe.IsMatch(m.Path ?? ""));

            report.Meshes = scene.MeshList.Count;
            report.Skins = scene.MeshList.Count(m => m.BoneList?.Count > 0);
            report.LodOnly = IsLodOnlyScene(scene);
            var tracks = RecordMotionTracks(scene, clip, report);
            if (clip != null && (tracks == 0 || report.Binding == "no_tracks"))
                return report.Failure("所选动作没有可用骨骼轨道。");
            if (!animOnly && report.Meshes == 0)
                return report.Failure("该模型条目没有可导出的网格，请切换其他外观。");

            if (animOnly)
            {
                scene.MeshList.Clear();
                scene.MaterialList.Clear();
                scene.TextureList.Clear();
            }

            var rebased = rebase && clip != null && !string.IsNullOrWhiteSpace(rebaseBone) && RebaseRootBone(scene, rebaseBone);
            foreach (var texture in scene.TextureList)
            {
                if (texture.Name != Path.GetFileName(texture.Name) || texture.Name.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
                    throw new InvalidDataException("贴图名称包含非法文件名字符。");
            }
            tTex = sw.ElapsedMilliseconds;

            EmitProgress(animOnly ? "加载动作…" : "加载模型…", 82);
            if (motionOnly)
            {
                WritePreviewMotion(outputFbx, scene.AnimationList[0]);
            }
            else
            {
                var previous = Directory.GetCurrentDirectory();
                try
                {
                    Directory.SetCurrentDirectory(outDir);
                    Fbx.Exporter.Export(outputFbx, scene, new Fbx.ExportOptions
                    {
                        eulerFilter = true,
                        filterPrecision = 0.25f,
                        exportAllNodes = true,
                        exportSkins = !animOnly,
                        exportAnimations = clip != null,
                        exportBlendShape = !animOnly,
                        boneSize = 10,
                        scaleFactor = 100,
                        fbxVersion = 3,
                        fbxFormat = 0
                    });
                }
                finally
                {
                    Directory.SetCurrentDirectory(previous);
                }
            }
            tFbx = sw.ElapsedMilliseconds;

            var writtenFiles = scene.TextureList.Select(t => t.Name)
                .Where(n => IsValidPngFile(Path.Combine(outDir, n))).ToHashSet(StringComparer.OrdinalIgnoreCase);
            var exportedTextureCount = writtenFiles.Count;
            var lodOnly = report.LodOnly && report.Meshes > 0;
            var durationSec = clip?.m_MuscleClip != null
                ? MathF.Max(0f, clip.m_MuscleClip.m_StopTime - clip.m_MuscleClip.m_StartTime)
                : 0f;

            return new
            {
                ok = true,
                meshes = scene.MeshList.Count,
                skins = scene.MeshList.Count(m => m.BoneList?.Count > 0),
                tracks,
                duration = Math.Round(durationSec, 3),
                textures = exportedTextureCount,
                materials = report.Materials,
                status = report.Status(exportedTextureCount, allTextures),
                diagnostics = report.Diagnostics(),
                diffuse_files = scene.MaterialList
                    .Where(m => m.Textures != null)
                    .SelectMany(m => m.Textures)
                    .Where(t => t.Dest == 0 && writtenFiles.Contains(t.Name))
                    .Select(t => t.Name)
                    .Distinct(StringComparer.OrdinalIgnoreCase)
                    .ToArray(),
                has_textures = exportedTextureCount > 0,
                rebased,
                lod_only = lodOnly,
                loaded_cabs = finalMgr.assetsFileList.Count,
                shape_cabs = !animOnly || includeShapes ? ShapeCabs(model) : [],
                timing_ms = new
                {
                    index = tIndex,
                    deps = tDeps - tIndex,
                    convert = tConvert - tDeps,
                    textures = tTex - tConvert,
                    fbx = tFbx - tTex,
                    total = tFbx,
                },
            };
        }
        finally
        {
            finalMgr.Clear();
            AssetsHelper.ClearOffsets();
        }
    }

    private static object HandleExportImage(JsonElement req, string gameRoot, Game game, CabMapLookup cabIndex)
    {
        var rel = req.GetProperty("source").GetString()!;
        var fullPath = Path.GetFullPath(Path.Combine(gameRoot, rel));
        var pathId = long.Parse(req.GetProperty("path_id").GetString()!, CultureInfo.InvariantCulture);
        var offset = req.TryGetProperty("offset", out var offEl) ? offEl.GetInt64() : -1L;
        var outputPng = Path.GetFullPath(req.GetProperty("output").GetString()!);
        var cab = ReadOptionalString(req, "cab");

        Directory.CreateDirectory(Path.GetDirectoryName(outputPng)!);

        var mgr = offset >= 0
            ? cabIndex.LoadCleanOffsets(game, [(fullPath, offset)])
            : cabIndex.LoadCleanWholeFiles(game, fullPath);
        try
        {
            var obj = Find<AnimeStudio.Object>(mgr, fullPath, pathId, cab);
            if (obj == null && offset >= 0)
            {
                offset = -1;
                mgr.Clear();
                mgr = cabIndex.LoadCleanWholeFiles(game, fullPath);
                obj = Find<AnimeStudio.Object>(mgr, fullPath, pathId, cab);
            }

            if (obj is Texture2D tex)
            {
                using var image = tex.ConvertToImage(true) ?? throw new InvalidOperationException("贴图解码失败。");
                using var data = image.Encode(SKEncodedImageFormat.Png, 100);
                using var fs = File.Create(outputPng);
                data.SaveTo(fs);
                return new { ok = true, width = image.Width, height = image.Height, stale_index_sources = cabIndex.StaleIndexSources };
            }

            if (obj is Sprite sprite)
            {
                var offsets = new Dictionary<string, HashSet<long>>(StringComparer.OrdinalIgnoreCase);
                if (offset >= 0) AddOffset(offsets, fullPath, offset);
                bool Include<T>(SerializedFile owner, PPtr<T>? ptr) where T : AnimeStudio.Object
                {
                    if (ptr == null || ptr.m_PathID == 0 || ptr.TryGet(out _)) return false;
                    var external = ExternalCab(owner, ptr);
                    if (external.Length == 0 || !cabIndex.TryResolveObject(game, external, ptr.m_PathID, typeof(T), out var loc))
                        return false;
                    AddOffset(offsets, loc.fullPath, loc.offset);
                    return true;
                }
                Sprite Reload()
                {
                    mgr.Clear();
                    mgr = cabIndex.LoadCleanOffsets(game, offsets, offset < 0 ? [fullPath] : null);
                    return Find<Sprite>(mgr, fullPath, pathId, cab)
                        ?? throw new InvalidOperationException("重载图集后未找到指定的 2D 图片资源。");
                }

                bool reload = Include(sprite.assetsFile, sprite.m_SpriteAtlas);
                reload |= Include(sprite.assetsFile, sprite.m_RD?.texture);
                reload |= Include(sprite.assetsFile, sprite.m_RD?.alphaTexture);
                if (reload) sprite = Reload();
                if (sprite.m_SpriteAtlas != null && sprite.m_SpriteAtlas.TryGet(out var atlas) &&
                    atlas.m_RenderDataMap.TryGetValue(sprite.m_RenderDataKey, out var entry))
                {
                    reload = Include(atlas.assetsFile, entry.texture);
                    reload |= Include(atlas.assetsFile, entry.alphaTexture);
                    if (reload) sprite = Reload();
                }

                SKBitmap? DecodeSprite()
                {
                    if (sprite.m_SpriteAtlas != null && sprite.m_SpriteAtlas.TryGet(out var owner) &&
                        owner.m_RenderDataMap.TryGetValue(sprite.m_RenderDataKey, out var renderData) &&
                        renderData.texture.TryGet(out _))
                    {
                        try
                        {
                            var decoded = sprite.GetImage();
                            if (decoded != null) return decoded;
                        }
                        catch (Exception) when (sprite.m_RD?.texture != null) { }
                    }
                    // 仅在原 Sprite 自身有可解析贴图时回退，仍按它自己的矩形裁剪。
                    if (sprite.m_RD?.texture == null || !sprite.m_RD.texture.TryGet(out _)) return null;
                    var saved = sprite.m_SpriteAtlas;
                    sprite.m_SpriteAtlas = new PPtr<SpriteAtlas>(0, 0, sprite.assetsFile);
                    try { return sprite.GetImage(); }
                    finally { sprite.m_SpriteAtlas = saved; }
                }
                using var image = DecodeSprite() ?? throw new InvalidOperationException("图标或图集贴图解码失败。");
                using var data = image.Encode(SKEncodedImageFormat.Png, 100);
                using var fs = File.Create(outputPng);
                data.SaveTo(fs);
                return new { ok = true, width = image.Width, height = image.Height, stale_index_sources = cabIndex.StaleIndexSources };
            }

            throw new InvalidOperationException(WithLoggerHint("未找到指定的 2D 图片资源。"));
        }
        finally
        {
            mgr.Clear();
            AssetsHelper.ClearOffsets();
        }
    }

    // 不能依赖 Face 名称：眉毛、头发等网格也可能带有表情通道。
    private static string[] ShapeCabs(GameObject root)
    {
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var renderer in ModelRenderers(root).OfType<SkinnedMeshRenderer>())
        {
            if (renderer.m_Mesh != null && renderer.m_Mesh.TryGet(out var mesh) && mesh?.m_Shapes?.channels?.Count > 0)
                names.Add(mesh.assetsFile.fileName);
        }
        return names.ToArray();
    }

    private static bool SkipShaderPrograms(Game game, JsonElement req) =>
        game.Type.IsSRGroup() || req.TryGetProperty("skip_external_shaders", out var skip) && skip.GetBoolean();

    private static string ExternalCab<T>(SerializedFile ownerFile, PPtr<T> pptr) where T : AnimeStudio.Object
    {
        if (pptr == null || pptr.m_FileID <= 0 || pptr.m_PathID == 0) return "";
        var exts = ownerFile.m_Externals;
        return pptr.m_FileID - 1 < exts.Count ? exts[pptr.m_FileID - 1].fileName : "";
    }

    private static T? Find<T>(AssetsManager mgr, string path, long id, string? cab) where T : AnimeStudio.Object =>
        mgr.assetsFileList.Where(f => CabMapLookup.Matches(f, path, cab))
            .SelectMany(f => f.Objects).OfType<T>().FirstOrDefault(o => o.m_PathID == id);
}
