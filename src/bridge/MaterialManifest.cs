using AnimeStudio;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    private static readonly Regex NonDiffuseNameRe = new(
        @"(?:_|^)(?:n|nm|nrm|normal|bump|m|mask|light|ao|spec|metallic|roughness|smooth|lut|sdf|shadow|" +
        @"emissive|emission|glow|fx|noise|detail|outline|metal|trans)(?:_|\d|$)",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

    private static readonly Regex DiffuseNameRe = new(
        @"(?:_d|_diff|_diffuse|_albedo|_basecolor|_base|_color|_col)(?:_[al]|_\d+)?$",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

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
            int emptyParts = 0;
            bool srAvatar = game.Type == GameType.SR && (root.m_Name.StartsWith("Avatar_", StringComparison.Ordinal) ||
                root.m_Name.StartsWith("NPC_Avatar_", StringComparison.Ordinal));
            LodOnly = true;
            foreach (var renderer in ModelRenderers(root, this))
            {
                renderer.m_GameObject.TryGet(out var owner);
                var mesh = renderer is SkinnedMeshRenderer skin ? skin.m_Mesh : owner?.m_MeshFilter?.m_Mesh;
                bool hasMesh = mesh != null && mesh.TryGet(out _);
                if (srAvatar && mesh is { m_PathID: not 0 } &&
                    owner?.m_Name is "Body" or "Body_01" or "Body_02" or "Hair" or "Hair_00" or "Hair_01" or "Face")
                {
                    // 只看最终加载结果：原生空指针不是缺件，已由辅助包补回的网格也不计缺失。
                    if (!hasMesh) Unresolved++;
                    else if (renderer.m_Materials.Count == 0 ||
                             renderer.m_Materials.Any(p => p == null || p.m_PathID == 0)) emptyParts++;
                }
                if (hasMesh)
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
            // 动态换装可能只剩眼影或特效材质，不能据此把空的脸、发、身体判为正常。
            if (Resolved.Count != 0) Unresolved += emptyParts;
            var slots = ReadNames(request, "texture_slots");
            var properties = ReadNames(request, "material_properties");
            static string ShaderCab(Material mat) => mat.m_Shader.m_FileID == 0
                ? mat.assetsFile.fileName : ExternalCab(mat.assetsFile, mat.m_Shader);
            var shaderNames = game.Type.IsSRGroup()
                ? SrShaderNames.Read(game, index, Resolved.Where(m => m.m_Shader != null)
                    .Select(m => (ShaderCab(m), m.m_Shader.m_PathID)))
                : null;
            foreach (var mat in Resolved)
            {
                var hints = PreviewMaterial(mat, properties);
                var bindings = new Dictionary<string, object>();
                hints["_slots"] = bindings;
                int missing = 0;
                if (mat.m_Shader is { m_PathID: not 0 } ptr && !ptr.TryGet(out _))
                {
                    if (shaderNames != null && shaderNames.TryGetValue((ShaderCab(mat), ptr.m_PathID), out var shader))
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

    private static (Dictionary<string, Texture2D> textures, HashSet<string> names) BindMaterialTextures(
        ModelConverter sc, Dictionary<string, Material> matByName, DiffusePolicy diffuse,
        ExportReport report, bool wantAllTextures)
    {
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
        return (texturesToDecode, usedTexNames);
    }
}
