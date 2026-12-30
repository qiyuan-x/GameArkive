using AnimeStudio;
using SkiaSharp;
using System.Collections.Concurrent;
using System.Globalization;
using System.Runtime.CompilerServices;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace GameArkive.Bridge;

/// <summary>
/// 常驻导出服务。ModelDependencies 负责依赖探测，导出使用新的 AssetsManager。
/// </summary>
internal static partial class ServeEngine
{
    private static QuietErrorLogger? _logger;

    private static readonly Regex NonDiffuseNameRe = new(
        @"(?:_|^)(?:n|nm|nrm|normal|bump|m|mask|light|ao|spec|metallic|roughness|smooth|lut|sdf|shadow|" +
        @"emissive|emission|glow|fx|noise|detail|outline|metal|trans)(?:_|\d|$)",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

    private static readonly Regex DiffuseNameRe = new(
        @"(?:_d|_diff|_diffuse|_albedo|_basecolor|_base|_color|_col)(?:_[al]|_\d+)?$",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

    private static readonly Regex LodPathRe = new(
        @"_LOD[1-9](?:$|_)",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

    [MethodImpl(MethodImplOptions.NoInlining)]
    public static void RunServeLoop(string gameRootArg, string mapBinArg, string gameTypeArg)
    {
        var gameRoot = Path.GetFullPath(gameRootArg);
        var mapBin = mapBinArg == "-" ? null : Path.GetFullPath(mapBinArg);
        _logger = new QuietErrorLogger();
        Logger.Default = _logger;
        Logger.Flags = LoggerEvent.Error;

        var defaultGame = GameResolver.Resolve(gameTypeArg);
        var cabIndex = new CabMapLookup(gameRoot, mapBin);

        Console.WriteLine("{\"ready\":true}");
        Console.Out.Flush();

        string? line;
        while ((line = Console.ReadLine()) != null)
        {
            if (string.IsNullOrWhiteSpace(line)) continue;
            _logger.ResetRecent();
            cabIndex.ResetDiagnostics();
            try
            {
                using var doc = JsonDocument.Parse(line);
                var root = doc.RootElement;
                var cmd = root.GetProperty("cmd").GetString();

                if (cmd == "quit")
                {
                    cabIndex.Clear();
                    Console.WriteLine("{\"ok\":true}");
                    Console.Out.Flush();
                    break;
                }
                if (cmd == "reload_map")
                {
                    var nextMap = root.GetProperty("map").GetString();
                    cabIndex.Load(string.IsNullOrEmpty(nextMap) || nextMap == "-" ? null : Path.GetFullPath(nextMap));
                    Console.WriteLine("{\"ok\":true}");
                    Console.Out.Flush();
                    continue;
                }

                var reqGame = root.TryGetProperty("game_type", out var gtEl) && gtEl.ValueKind == JsonValueKind.String
                    ? GameResolver.Resolve(gtEl.GetString())
                    : defaultGame;

                if (cmd == "export_fbx")
                {
                    var res = HandleExportFbx(root, gameRoot, reqGame, cabIndex);
                    Console.WriteLine(JsonSerializer.Serialize(res));
                    Console.Out.Flush();
                    continue;
                }
                if (cmd == "export_textures_only")
                {
                    var res = HandleExportTexturesOnly(root, gameRoot, reqGame, cabIndex);
                    Console.WriteLine(JsonSerializer.Serialize(res));
                    Console.Out.Flush();
                    continue;
                }
                if (cmd == "export_image")
                {
                    var res = HandleExportImage(root, gameRoot, reqGame, cabIndex);
                    Console.WriteLine(JsonSerializer.Serialize(res));
                    Console.Out.Flush();
                    continue;
                }

                Console.WriteLine(JsonSerializer.Serialize(new { ok = false, error = $"未知命令: {cmd}" }));
                Console.Out.Flush();
            }
            catch (Exception ex)
            {
                var report = new ExportReport(cabIndex, null);
                Console.WriteLine(JsonSerializer.Serialize(report.Failure(ex.Message)));
                Console.Out.Flush();
            }
        }
    }

    private static void EmitProgress(string stage, int pct)
    {
        Console.WriteLine(JsonSerializer.Serialize(new { progress = true, stage, pct }));
        Console.Out.Flush();
    }

    private static string WithLoggerHint(string baseMessage)
    {
        var hint = _logger?.GetRecentSummary();
        return string.IsNullOrWhiteSpace(hint) ? baseMessage : $"{baseMessage}（底层日志：{hint}）";
    }

    private static string ReadOptionalString(JsonElement req, string prop)
    {
        return req.TryGetProperty(prop, out var el) && el.ValueKind == JsonValueKind.String
            ? (el.GetString() ?? "")
            : "";
    }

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

        void MergeExtraAnimationTracks(ModelConverter sc)
        {
            // 合并前检查第二片自己的主骨轨，不能拿第一片或其他部件的装饰轨充数。
            if (baseClipId.HasValue && (sc.AnimationList.Count < 2 ||
                !sc.AnimationList[1].TrackList.Any(t => !string.IsNullOrEmpty(t.Path) &&
                    (requiredBasePaths.Count == 0 || requiredBasePaths.Any(p =>
                        t.Path == p || t.Path.EndsWith("/" + p, StringComparison.Ordinal))) &&
                    t.Translations.Count + t.Rotations.Count + t.EulerRotations.Count + t.Scalings.Count > 0)))
                throw new InvalidDataException("基础动作没有可用骨骼轨道。");
            if (sc.AnimationList.Count < 2) return;
            var primary = sc.AnimationList[0];
            // 同一脸部网格上有多个表情通道，不能按节点路径去重。
            var tracks = new Dictionary<(string Path, string? Channel), ImportedAnimationKeyframedTrack>();
            foreach (var tr in primary.TrackList)
            {
                if (!string.IsNullOrEmpty(tr.Path))
                    tracks.TryAdd((tr.Path, tr.BlendShape?.ChannelName), tr);
            }
            for (int i = 1; i < sc.AnimationList.Count; i++)
            {
                foreach (var btr in sc.AnimationList[i].TrackList)
                {
                    if (string.IsNullOrEmpty(btr.Path)) continue;
                    var key = (btr.Path, btr.BlendShape?.ChannelName);
                    if (!tracks.TryGetValue(key, out var existing))
                    {
                        primary.TrackList.Add(btr);
                        tracks[key] = btr;
                    }
                    else
                    {
                        if (existing.Translations.Count == 0 && btr.Translations.Count > 0)
                            existing.Translations.AddRange(btr.Translations);
                        if (existing.Rotations.Count == 0 && existing.EulerRotations.Count == 0)
                        {
                            existing.Rotations.AddRange(btr.Rotations);
                            existing.EulerRotations.AddRange(btr.EulerRotations);
                        }
                        if (existing.Scalings.Count == 0 && btr.Scalings.Count > 0)
                            existing.Scalings.AddRange(btr.Scalings);
                    }
                }
            }
            sc.AnimationList.RemoveRange(1, sc.AnimationList.Count - 1);
        }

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
            if ((baseClipId.HasValue || requiredBasePaths.Count > 0) && curBaseClip == null)
            {
                report.Binding = "missing_base_clip";
                throw new InvalidDataException("未找到或无法读取必需的基础动作。");
            }
            var mergedInputs = new List<AnimationClip>();
            if (curClip != null)
            {
                mergedInputs.Add(curClip);
                if (curBaseClip != null) mergedInputs.Add(curBaseClip);
                mergedInputs.AddRange(curExtraClips);
            }
            var clipList = mergedInputs.ToArray();
            if (curMgr.Game.Type.IsSRGroup() && clipList.Any(c => !SrAnimationReader.EnsureAlignedSrAcl(c)))
            {
                report.AlignmentWarning = true;
                throw new InvalidDataException("动画数据未能按 16 字节对齐，已停止解码。");
            }
            report.ExpectedBones = clipList
                .SelectMany(c => c.m_ClipBindingConstant?.genericBindings ?? [])
                .Where(b => b.typeID == ClassIDType.Transform).Select(b => b.path).Distinct().Count();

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
                if (mergedInputs.Count > 1) MergeExtraAnimationTracks(scAnim);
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
                if (mergedInputs.Count > 1) MergeExtraAnimationTracks(sc);
            }
            finally
            {
                curModel.m_Animator = animator;
                foreach (var (mat, envs) in savedTexEnvs)
                    mat.m_SavedProperties.m_TexEnvs = envs;
            }

            // 2) 解析每个材质需要导出的贴图并重建 ImportedMaterial.Textures 绑定：
            //    每个材质最多绑定一张主色图，其他槽位由请求清单解释。
            var texturesToDecode = new Dictionary<string, Texture2D>(StringComparer.OrdinalIgnoreCase);
            var usedTexNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

            foreach (var impMat in sc.MaterialList)
            {
                if (string.IsNullOrEmpty(impMat.Name) || !matByName.TryGetValue(impMat.Name, out var unityMat)) continue;
                var envs = unityMat.m_SavedProperties?.m_TexEnvs;
                if (envs == null || envs.Count == 0) continue;

                impMat.Textures ??= new List<ImportedMaterialTexture>();
                var allCandidates = new List<(string slot, UnityTexEnv env, Texture2D tex, string pngName, int diffuseScore, int auxDest)>();

                foreach (var kv in envs)
                {
                    if (!kv.Value.m_Texture.TryGet(out var texObj) || texObj is not Texture2D tex2d) continue;
                    var cleanName = SanitizeTextureFileName(tex2d.m_Name);
                    if (string.IsNullOrEmpty(cleanName)) continue;
                    var pngName = cleanName + ".png";
                    if (!report.Textures.TryGetValue(pngName, out var selected) || !ReferenceEquals(selected, tex2d)) continue;
                    var slot = kv.Key ?? "";

                    int diffScore = diffuse.Score(slot, cleanName);
                    int auxDest = ResolveAuxTextureDest(slot, cleanName);
                    allCandidates.Add((slot, kv.Value, tex2d, pngName, diffScore, auxDest));
                }

                if (allCandidates.Count == 0) continue;

                // 选出唯一最优漫反射贴图（diffuseScore > 0）
                int bestIdx = -1;
                int bestScore = 0;
                for (int i = 0; i < allCandidates.Count; i++)
                {
                    if (allCandidates[i].diffuseScore > bestScore)
                    {
                        bestScore = allCandidates[i].diffuseScore;
                        bestIdx = i;
                    }
                }

                var seenInMat = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                if (bestIdx >= 0)
                {
                    var best = allCandidates[bestIdx];
                    if (seenInMat.Add(best.pngName))
                    {
                        impMat.Textures.Add(new ImportedMaterialTexture
                        {
                            Name = best.pngName,
                            Dest = 0,
                            Offset = best.env.m_Offset,
                            Scale = best.env.m_Scale,
                        });
                        texturesToDecode.TryAdd(best.pngName, best.tex);
                        usedTexNames.Add(best.pngName);
                    }
                }

                if (wantAllTextures || bestIdx < 0)
                {
                    for (int i = 0; i < allCandidates.Count; i++)
                    {
                        if (i == bestIdx) continue;
                        var cand = allCandidates[i];
                        if (!wantAllTextures && diffuse.Excluded(cand.slot, Path.GetFileNameWithoutExtension(cand.pngName)))
                            continue;
                        if (!seenInMat.Add(cand.pngName)) continue;
                        impMat.Textures.Add(new ImportedMaterialTexture
                        {
                            Name = cand.pngName,
                            Dest = cand.auxDest,
                            Offset = cand.env.m_Offset,
                            Scale = cand.env.m_Scale,
                        });
                        texturesToDecode.TryAdd(cand.pngName, cand.tex);
                        usedTexNames.Add(cand.pngName);
                    }
                }
            }

            // 3) 多核并行解码 Texture2D -> PNG 字节，并回填真实字节到 scene.TextureList
            //    注意：Fbx.Exporter.Export 会把 scene.TextureList 中的 Data 写出到磁盘，绝不能塞空流覆盖文件！
            var encodedTextures = new ConcurrentDictionary<string, byte[]>(StringComparer.OrdinalIgnoreCase);

            if (texturesToDecode.Count > 0)
            {
                Parallel.ForEach(
                    texturesToDecode,
                    new ParallelOptions { MaxDegreeOfParallelism = degreeOfParallelism },
                    kv =>
                    {
                        var dst = Path.Combine(targetDir, kv.Key);
                        try
                        {
                            if (File.Exists(dst))
                            {
                                var existing = File.ReadAllBytes(dst);
                                if (IsValidPng(existing))
                                {
                                    encodedTextures[kv.Key] = existing;
                                    return;
                                }
                            }
                            using var image = kv.Value.ConvertToImage(true);
                            if (image == null) return;
                            using var data = image.Encode(SKEncodedImageFormat.Png, 100);
                            var bytes = data.ToArray();
                            if (IsValidPng(bytes))
                                encodedTextures[kv.Key] = bytes;
                        }
                        catch
                        {
                            // 单张异常贴图不阻塞整体导出
                        }
                    });
            }

            foreach (var name in usedTexNames)
            {
                if (!encodedTextures.TryGetValue(name, out var bytes) || !IsValidPng(bytes)) continue;
                using var ms = new MemoryStream(bytes, writable: false);
                sc.TextureList.Add(new ImportedTexture(ms, name));
            }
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

            var tracks = scene.AnimationList.Sum(a => a.TrackList.Count);
            report.Meshes = scene.MeshList.Count;
            report.Skins = scene.MeshList.Count(m => m.BoneList?.Count > 0);
            report.LodOnly = IsLodOnlyScene(scene);
            report.Tracks = tracks;
            report.ConvertedBones = scene.AnimationList.SelectMany(a => a.TrackList)
                .Count(t => t.Rotations.Count + t.EulerRotations.Count + t.Translations.Count + t.Scalings.Count > 0);
            report.Binding = clip == null ? "static" :
                tracks == 0 || (report.ExpectedBones > 0 && report.ConvertedBones == 0) ? "no_tracks" : "ok";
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

    /// <summary>
    /// 仅补全该模型缓存目录中缺失的通道贴图（法线/遮罩/光照/MatCap 等）：
    /// - 跳过磁盘上已存在且 PNG 头完整的文件（支持跨重启断点续传）；
    /// - 采用 .part -> 原子重命名落盘，中途退出不留半截坏文件；
    /// - 支持 low_priority 低核数并行，不抢占前台体验。
    /// </summary>
    private static object HandleExportTexturesOnly(JsonElement req, string gameRoot, Game game, CabMapLookup cabIndex)
    {
        var modelRel = req.GetProperty("model_source").GetString()!;
        var modelCab = ReadOptionalString(req, "model_cab");
        var modelPath = Path.GetFullPath(Path.Combine(gameRoot, modelRel));
        var modelId = long.Parse(req.GetProperty("model_id").GetString()!, CultureInfo.InvariantCulture);
        var modelOffset = req.TryGetProperty("model_offset", out var mo) ? mo.GetInt64() : -1L;
        var outDir = Path.GetFullPath(req.GetProperty("output_dir").GetString()!);
        var lowPriority = !req.TryGetProperty("low_priority", out var lp) || lp.GetBoolean();
        var maxDop = lowPriority
            ? Math.Clamp(Environment.ProcessorCount / 4, 1, 4)
            : Math.Max(2, Environment.ProcessorCount);

        var auxOffsets = ReadAuxOffsets(req, gameRoot, false, cabIndex);
        cabIndex.EnsureLoaded();
        Directory.CreateDirectory(outDir);

        var plan = DiscoverModel(game, cabIndex, modelPath, modelId, modelOffset, auxOffsets, modelCab,
            skipExternalShaders: SkipShaderPrograms(game, req));
        var finalMgr = plan.Load(game, cabIndex);
        try
        {
            var model = Find<GameObject>(finalMgr, modelPath, modelId, modelCab)
                ?? throw new InvalidOperationException(WithLoggerHint("资源包中未找到选定模型。"));

            var report = new ExportReport(cabIndex, plan.Truncation(req));
            report.ReadMaterials(model, req, game);
            var allTextures = report.Textures;

            int skipped = 0;
            int decoded = 0;
            int failed = 0;
            var missing = new List<KeyValuePair<string, Texture2D>>();
            foreach (var kv in allTextures)
            {
                var dst = Path.Combine(outDir, kv.Key);
                if (IsValidPngFile(dst))
                    skipped++;
                else
                    missing.Add(kv);
            }

            if (missing.Count > 0)
            {
                Parallel.ForEach(
                    missing,
                    new ParallelOptions { MaxDegreeOfParallelism = maxDop },
                    kv =>
                    {
                        var dst = Path.Combine(outDir, kv.Key);
                        var tmp = dst + $".{Environment.CurrentManagedThreadId}.part";
                        try
                        {
                            using var image = kv.Value.ConvertToImage(true);
                            if (image == null)
                            {
                                Interlocked.Increment(ref failed);
                                return;
                            }
                            using var data = image.Encode(SKEncodedImageFormat.Png, 100);
                            var bytes = data.ToArray();
                            if (!IsValidPng(bytes))
                            {
                                Interlocked.Increment(ref failed);
                                return;
                            }
                            File.WriteAllBytes(tmp, bytes);
                            File.Move(tmp, dst, overwrite: true);
                            Interlocked.Increment(ref decoded);
                        }
                        catch
                        {
                            try { if (File.Exists(tmp)) File.Delete(tmp); } catch { }
                            Interlocked.Increment(ref failed);
                        }
                    });
            }

            return new
            {
                ok = true,
                status = report.Status(skipped + decoded, true),
                diagnostics = report.Diagnostics(),
                materials = report.Materials,
                total = allTextures.Count,
                files = allTextures.Keys.Order(StringComparer.OrdinalIgnoreCase).ToArray(),
                decoded,
                skipped,
                failed,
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

    private sealed class ExportReport(CabMapLookup index, string? truncated)
    {
        public int Meshes, Skins, Tracks, Unresolved, ExpectedBones, ConvertedBones;
        public bool LodOnly, AlignmentWarning;
        public string Binding = "static";
        public readonly Dictionary<string, object> Materials = new(StringComparer.Ordinal);
        public readonly Dictionary<string, Texture2D> Textures = new(StringComparer.OrdinalIgnoreCase);
        public readonly HashSet<Material> Resolved = [];

        public object Failure(string error) => new
        {
            ok = false, error, status = Status(0, false), diagnostics = Diagnostics(),
        };

        public object Status(int written, bool full) => new
        {
            geometry = Meshes == 0 ? "empty" : LodOnly ? "lod_only" : "ok",
            binding = Binding,
            material = Unresolved > 0 || truncated != null
                ? Resolved.Count > 0 ? "partial" : "unresolved"
                : Resolved.Count > 0 ? "ok" : "none",
            texture = written == 0 ? Textures.Count > 0 || Unresolved > 0 ? "missing" : "none"
                : Unresolved > 0 || truncated != null ? "partial"
                : written == Textures.Count ? "complete" : full ? "partial" : "base_only",
        };

        public object Diagnostics() => new
        {
            meshes = Meshes, skins = Skins, tracks = Tracks, materials = Resolved.Count,
            unresolved_refs = Unresolved, missing_sources = index.MissingSources.Count,
            stale_index_sources = index.StaleIndexSources,
            dependency_truncated = truncated, alignment_warning = AlignmentWarning,
            input_bone_paths = ExpectedBones, exported_bone_tracks = ConvertedBones,
            track_warning = ExpectedBones > 0 && ConvertedBones == 0 ? "no_bone_tracks" :
                ConvertedBones < ExpectedBones ? "partial_coverage" : null,
        };

        public void ReadMaterials(GameObject root, JsonElement request, Game game)
        {
            LodOnly = true;
            foreach (var renderer in ModelRenderers(root, this))
            {
                renderer.m_GameObject.TryGet(out var owner);
                var mesh = renderer is SkinnedMeshRenderer skin ? skin.m_Mesh : owner?.m_MeshFilter?.m_Mesh;
                if (mesh != null && mesh.TryGet(out _))
                {
                    Meshes++;
                    if (renderer is SkinnedMeshRenderer { m_Bones.Count: > 0 }) Skins++;
                    LodOnly &= LodPathRe.IsMatch(owner?.m_Name ?? "");
                }
                foreach (var ptr in renderer.m_Materials)
                {
                    if (ptr == null || ptr.m_PathID == 0) continue;
                    if (ptr.TryGet(out var mat)) Resolved.Add(mat);
                    else Unresolved++;
                }
            }
            var slots = ReadNames(request, "texture_slots");
            var properties = ReadNames(request, "material_properties");
            var shaderNames = game.Type.IsSRGroup()
                ? SrShaderNames.Read(game, index, Resolved.Where(m => m.m_Shader != null)
                    .Select(m => (ExternalCab(m.assetsFile, m.m_Shader), m.m_Shader.m_PathID)))
                : null;
            foreach (var mat in Resolved)
            {
                var hints = PreviewMaterial(mat, properties);
                var bindings = new Dictionary<string, object>();
                hints["_slots"] = bindings;
                int missing = 0;
                if (mat.m_Shader is { m_PathID: not 0 } ptr && !ptr.TryGet(out _))
                {
                    if (shaderNames != null && shaderNames.TryGetValue((ExternalCab(mat.assetsFile, ptr), ptr.m_PathID), out var shader))
                        hints["shader"] = shader;
                    else missing++;
                }
                if (mat.m_SavedProperties?.m_TexEnvs != null)
                {
                    foreach (var (slot, env) in mat.m_SavedProperties.m_TexEnvs)
                    {
                        if (env.m_Texture == null || env.m_Texture.m_PathID == 0) continue;
                        if (!env.m_Texture.TryGet(out var obj) || obj is not Texture2D tex) { missing++; continue; }
                        var name = SanitizeTextureFileName(tex.m_Name);
                        if (name.Length == 0) { missing++; continue; }
                        var file = name + ".png";
                        if (!Textures.TryAdd(file, tex) && !ReferenceEquals(Textures[file], tex))
                        {
                            // 同名而不同物理对象不能冒充同一份已解析贴图。
                            missing++;
                            continue;
                        }
                        if (!slots.Contains(slot)) continue;
                        hints[slot] = file;
                        var binding = new Dictionary<string, object>
                        {
                            ["file"] = file,
                            ["scale"] = new[] { env.m_Scale.X, env.m_Scale.Y },
                            ["offset"] = new[] { env.m_Offset.X, env.m_Offset.Y },
                        };
                        if (ReadSmallFloatTable(tex) is { } values) binding["rgbaHalf"] = values;
                        bindings[slot] = binding;
                    }
                }
                hints["unresolved_refs"] = missing;
                Unresolved += missing;
                if (!string.IsNullOrEmpty(mat.m_Name)) Materials.TryAdd(mat.m_Name, hints);
            }
        }
    }

    private static IEnumerable<Renderer> ModelRenderers(GameObject root, ExportReport? report = null)
    {
        var visited = new HashSet<GameObject>();
        var pending = new Stack<GameObject>();
        pending.Push(root);
        while (pending.TryPop(out var go))
        {
            if (!visited.Add(go)) continue;
            foreach (var comp in go.m_Components)
            {
                if (!comp.TryGet(out var obj))
                {
                    if (report != null && comp.m_FileID > 0 && comp.m_PathID != 0) report.Unresolved++;
                    continue;
                }
                if (obj is Transform transform)
                {
                    foreach (var child in transform.m_Children)
                    {
                        if (child.TryGet(out Transform tr) && tr.m_GameObject.TryGet(out var childGo))
                            pending.Push(childGo);
                        else if (report != null && child.m_PathID != 0) report.Unresolved++;
                    }
                }
                else if (obj is SkinnedMeshRenderer or MeshRenderer)
                    yield return (Renderer)obj;
            }
        }
    }

    private static bool IsValidPng(byte[]? bytes)
    {
        return bytes != null
            && bytes.Length > 64
            && bytes[0] == 0x89
            && bytes[1] == 0x50
            && bytes[2] == 0x4E
            && bytes[3] == 0x47;
    }

    private static bool IsValidPngFile(string path)
    {
        try
        {
            var info = new FileInfo(path);
            if (!info.Exists || info.Length <= 64) return false;
            Span<byte> hdr = stackalloc byte[8];
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            int n = fs.Read(hdr);
            return n == 8
                && hdr[0] == 0x89
                && hdr[1] == 0x50
                && hdr[2] == 0x4E
                && hdr[3] == 0x47
                && hdr[4] == 0x0D
                && hdr[5] == 0x0A
                && hdr[6] == 0x1A
                && hdr[7] == 0x0A;
        }
        catch
        {
            return false;
        }
    }

    private static HashSet<string> ReadNames(JsonElement req, string field)
    {
        var names = new HashSet<string>(StringComparer.Ordinal);
        if (req.TryGetProperty(field, out var list) && list.ValueKind == JsonValueKind.Array)
            foreach (var item in list.EnumerateArray())
                if (item.ValueKind == JsonValueKind.String && item.GetString() is string name)
                    names.Add(name);
        return names;
    }

    // 小型浮点查找表保留原始行序和 HDR 值，不能从 8 位预览 PNG 反推。
    private static float[]? ReadSmallFloatTable(Texture2D tex)
    {
        if (tex.m_TextureFormat != TextureFormat.RGBAHalf ||
            tex.m_Width is < 1 or > 16 || tex.m_Height is < 1 or > 16) return null;
        int count = tex.m_Width * tex.m_Height * 4;
        byte[]? bytes;
        try { bytes = tex.image_data?.GetData(); }
        catch (IOException) { return null; }
        if (bytes == null || bytes.Length < count * 2) return null;
        var values = new float[count];
        for (int i = 0; i < count; i++)
        {
            values[i] = (float)BitConverter.ToHalf(bytes, i * 2);
            if (!float.IsFinite(values[i])) return null;
        }
        return values;
    }

    // FBX 不保留原始着色器的裁剪、混合和阴影参数。只传预览需要的有限值。
    private static Dictionary<string, object> PreviewMaterial(Material material, HashSet<string> extra)
    {
        var result = new Dictionary<string, object>();
        result["shader"] = material.m_Shader != null && material.m_Shader.TryGet(out var shader)
            ? shader.m_ParsedForm?.m_Name ?? shader.m_Name ?? "" : "";
        var props = material.m_SavedProperties;
        if (props?.m_Floats != null)
        {
            foreach (var (key, value) in props.m_Floats)
            {
                if (!extra.Contains(key) && key is not ("_Cull" or "_CullMode" or "_AlphaClip" or "_Cutoff" or "_UseAlpha" or "_Surface"
                    or "_SrcBlend" or "_DstBlend" or "_ZWrite"))
                    continue;
                if (float.IsFinite(value)) result[key] = value;
            }
        }
        if (props?.m_Colors != null)
        {
            foreach (var (key, color) in props.m_Colors)
            {
                if (!extra.Contains(key)) continue;
                float[] rgba = { color.R, color.G, color.B, color.A };
                if (rgba.All(float.IsFinite)) result[key] = rgba;
            }
        }
        return result;
    }

    private sealed class DiffusePolicy(JsonElement request)
    {
        private readonly HashSet<string> slots = ReadNames(request, "diffuse_slots");
        private readonly Regex[] exclusions = ReadNames(request, "non_diffuse_patterns")
            .Select(p => new Regex(p, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant,
                TimeSpan.FromMilliseconds(100))).ToArray();

        public bool Excluded(string slot, string name) =>
            exclusions.Any(re => re.IsMatch(slot) || re.IsMatch(name)) ||
            NonDiffuseNameRe.IsMatch(name) || Regex.IsMatch(slot, "Normal|Bump|Mask|Specular", RegexOptions.IgnoreCase);

        public int Score(string slot, string name)
        {
            bool main = slot is "_MainTex" or "_BaseMap" or "_AlbedoMap";
            bool color = DiffuseNameRe.IsMatch(name);
            if (slots.Contains(slot)) return color ? 120 : 110;
            if (main && color) return 100;
            if (Excluded(slot, name)) return 0;
            if (main) return 90;
            return color ? 70 : 0;
        }
    }

    private static int ResolveAuxTextureDest(string slot, string cleanName)
    {
        if (slot == "_BumpMap" || slot.Contains("Normal", StringComparison.OrdinalIgnoreCase) || Regex.IsMatch(cleanName, @"(?:_n|_nm|_nrm|_normal)(?:_|\d|$)", RegexOptions.IgnoreCase))
            return 1;
        if (slot.Contains("Specular", StringComparison.OrdinalIgnoreCase))
            return 2;
        return 3;
    }

    private static string SanitizeTextureFileName(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return "";
        var clean = Path.GetFileName(raw.Trim());
        if (clean.EndsWith(".png", StringComparison.OrdinalIgnoreCase))
            clean = clean[..^4];
        foreach (var ch in Path.GetInvalidFileNameChars())
            clean = clean.Replace(ch, '_');
        return clean.Trim();
    }

    private static string ExternalCab<T>(SerializedFile ownerFile, PPtr<T> pptr) where T : AnimeStudio.Object
    {
        if (pptr == null || pptr.m_FileID <= 0 || pptr.m_PathID == 0) return "";
        var exts = ownerFile.m_Externals;
        return pptr.m_FileID - 1 < exts.Count ? exts[pptr.m_FileID - 1].fileName : "";
    }

    private static T? Find<T>(AssetsManager mgr, string path, long id, string? cab) where T : AnimeStudio.Object =>
        mgr.assetsFileList.Where(f => CabMapLookup.Matches(f, path, cab))
            .SelectMany(f => f.Objects).OfType<T>().FirstOrDefault(o => o.m_PathID == id);

    private static bool RebaseRootBone(ModelConverter scene, string boneName)
    {
        var suffix = "/" + boneName.TrimStart('/');
        var tracks = scene.AnimationList.SelectMany(a => a.TrackList)
            .Where(t => t.Path?.EndsWith(suffix, StringComparison.Ordinal) == true && t.Translations.Count > 0)
            .ToList();
        if (tracks.Count != 1) return false;
        var keys = tracks[0].Translations;
        var first = keys[0].value;
        if (Math.Abs(first.Y) < 20) return false;
        foreach (var key in keys)
        {
            var p = key.value;
            key.value = new Vector3(p.X, p.Y - first.Y + 1.05f, p.Z);
        }
        return true;
    }
}
