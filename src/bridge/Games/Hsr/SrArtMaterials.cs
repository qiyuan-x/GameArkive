using AnimeStudio;
using System.Text.RegularExpressions;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    // 几何文件没有向外的材质引用。只接受同外观独立 Art 根反向指回的原始 Mesh。
    private static readonly Regex SrModelName = new(
        @"^(?:Avatar_(?<art>[A-Za-z0-9_]+_\d{2})_Model_Chara|Monster_(?<art>W\d+_[A-Za-z0-9_]+_\d{2}(?:_Weapon|_Limb)?)_Model)$",
        RegexOptions.CultureInvariant);

    private readonly record struct SrRef(string Cab, long Id);
    private sealed class SrAssets(AssetsManager manager) : IDisposable
    {
        public void Dispose() => manager.Clear();
    }

    private static bool SrMask(Game game, Renderer renderer) =>
        game.Type == GameType.SR && renderer is SkinnedMeshRenderer &&
        renderer.m_GameObject.TryGet(out var owner) && owner.m_Name == "Face_Mask" &&
        renderer.m_Materials.Count > 0 && renderer.m_Materials.All(p => p is { m_FileID: > 0, m_PathID: not 0 });

    private static SrRef Reference<T>(SerializedFile file, PPtr<T> ptr) where T : AnimeStudio.Object =>
        new(ptr.m_FileID == 0 ? file.fileName : ExternalCab(file, ptr), ptr.m_PathID);

    private static SrAssets? BindSrArt(GameObject root, Game game, CabMapLookup index)
    {
        if (game.Type != GameType.SR) return null;
        try
        {
            var skins = ModelRenderers(root).OfType<SkinnedMeshRenderer>().ToArray();
            // 玲可、米沙等直接引用的模板材质也和 Shader 同包，不能整包加载。
            var masks = skins.Where(s => SrMask(game, s)).ToArray();
            if (masks.Length != 0)
                return LoadSrSlots(game, index, masks, masks.Select(s =>
                    s.m_Materials.Select(p => Reference(s.assetsFile, p)).ToArray()).ToArray());

            var slots = FindSrSlots(root, game, index, skins);
            return slots == null ? null : LoadSrSlots(game, index, skins, slots);
        }
        catch (Exception ex) when (ex is IOException or InvalidOperationException or ArgumentException
                                  or IndexOutOfRangeException or OverflowException or KeyNotFoundException)
        {
            // 附加对象损坏时保留原模型，按原始空槽或未解析指针报告降级。
            return null;
        }
    }

    private static Dictionary<string, HashSet<long>>? SrOffsets(CabMapLookup index, IEnumerable<string> cabs)
    {
        var offsets = new Dictionary<string, HashSet<long>>(StringComparer.OrdinalIgnoreCase);
        foreach (var cab in cabs.Distinct())
        {
            if (!index.TryResolveCab(cab, out var paths) || paths.Count != 1) return null;
            AddOffset(offsets, paths[0].fullPath, paths[0].offset);
        }
        return offsets;
    }

    private static bool SrLocated(CabMapLookup index, SerializedFile file) =>
        index.TryResolveCab(file.fileName, out var paths) && paths.Count == 1 &&
        CabMapLookup.Matches(file, paths[0].fullPath, file.fileName) && file.offset == paths[0].offset;

    private static SrRef[][]? FindSrSlots(GameObject root, Game game, CabMapLookup index,
        SkinnedMeshRenderer[] skins)
    {
        if (SrModelName.Match(root.m_Name ?? "") is not { Success: true } match)
            return null;
        var source = root.assetsFile;
        if (!SrLocated(index, source)) return null;
        if (skins.Length == 0 || skins.Any(s => s.assetsFile != source || s.m_Materials.Any(p => p?.m_PathID != 0) ||
                s.m_Mesh == null ||
                s.m_Mesh.m_FileID != 0 || !s.m_Mesh.TryGet(out var mesh) ||
                mesh.m_SubMeshes.Count != s.m_Materials.Count || s.m_Materials.Count == 0))
            return null;

        var users = index.Users(root.assetsFile.fileName);
        if (users.Count == 0 || SrOffsets(index, users) is not { } offsets) return null;
        var candidates = index.LoadCleanOffsets(game, offsets, metadataOnly: true);
        SrRef[][]? slots = null;
        try
        {
            var files = candidates.assetsFileList.Where(f => users.Contains(f.fileName)).ToArray();
            if (files.Length != users.Count || files.Select(f => f.fileName).Distinct().Count() != users.Count ||
                files.Any(f => !SrLocated(index, f))) return null;
            foreach (var file in files)
            {
                foreach (var info in file.m_Objects.Where(o => (ClassIDType)o.classID == ClassIDType.GameObject))
                {
                    var go = new GameObject(new ObjectReader(file.reader, file, info, game));
                    file.AddObject(go);
                }
                var roots = file.Objects.OfType<GameObject>().Where(go => go.m_Name == "Art_" + match.Groups["art"].Value).ToList();
                if (roots.Count == 0) continue;
                foreach (var info in file.m_Objects)
                {
                    var type = (ClassIDType)info.classID;
                    if (type == ClassIDType.Transform)
                        file.AddObject(new Transform(new ObjectReader(file.reader, file, info, game)));
                    if (type == ClassIDType.SkinnedMeshRenderer)
                        file.AddObject(new SkinnedMeshRenderer(new ObjectReader(file.reader, file, info, game)));
                }
                foreach (var art in roots)
                {
                    if (!art.m_Components.Any(p => p.m_FileID == 0 && p.TryGet<Transform>(out var t) && t.m_Father.m_PathID == 0)) continue;
                    if (slots != null) return null;
                    var renderers = ModelRenderers(art).OfType<SkinnedMeshRenderer>().ToArray();
                    slots = new SrRef[skins.Length][];
                    for (int i = 0; i < skins.Length; i++)
                    {
                        var skin = skins[i];
                        var sources = renderers.Where(s => s.assetsFile == file && s.m_Mesh.m_PathID == skin.m_Mesh.m_PathID &&
                            ExternalCab(file, s.m_Mesh) == root.assetsFile.fileName).ToList();
                        if (sources.Count != 1 || sources[0].m_Materials.Any(p => p == null || p.m_PathID == 0) ||
                            !sources[0].m_GameObject.TryGet(out var owner) ||
                            !skin.m_GameObject.TryGet(out var part) || owner.m_Name != part.m_Name ||
                            sources[0].m_Bones.Count != skin.m_Bones.Count ||
                            sources[0].m_Materials.Count != skin.m_Materials.Count) return null;
                        slots[i] = sources[0].m_Materials.Select(p => Reference(file, p)).ToArray();
                    }
                }
            }
        }
        finally { candidates.Clear(); }
        return slots;
    }

    private static SrAssets? LoadSrSlots(Game game, CabMapLookup index,
        SkinnedMeshRenderer[] skins, SrRef[][] slots, SkinnedMeshRenderer[]? originals = null)
    {
        // Art 内部和外部材质同等处理。部分面部模板材质与大量
        // Shader 同包，只反序列化槽位指向的 Material 和 Texture2D，不展开程序。
        var materials = slots.SelectMany(row => row).ToHashSet();
        var textures = new HashSet<SrRef>();
        // 附加槽可能复用已挂接的同一对象。沿用实例，避免把同一张图判为同名冲突。
        var pointers = new Dictionary<SrRef, PPtr<Material>>();
        var loaded = new Dictionary<SrRef, Texture2D>();
        foreach (var ptr in (originals ?? []).SelectMany(s => s.m_Materials))
        {
            if (ptr == null || !ptr.TryGet(out var mat) || !SrLocated(index, mat.assetsFile)) continue;
            var key = new SrRef(mat.assetsFile.fileName, mat.m_PathID);
            if (materials.Contains(key)) pointers.TryAdd(key, ptr);
            foreach (var (_, env) in mat.m_SavedProperties?.m_TexEnvs ?? [])
                if (env.m_Texture != null && env.m_Texture.TryGet(out var tex) && tex is Texture2D image && SrLocated(index, image.assetsFile))
                    loaded.TryAdd(new(image.assetsFile.fileName, image.m_PathID), image);
        }
        void Bind()
        {
            // FBX 的材质表按名称寻址。两个不同物理对象同名时不能任取其一。
            if (originals != null)
            {
                var names = new Dictionary<string, SrRef>(StringComparer.Ordinal);
                foreach (var ptr in originals.SelectMany(s => s.m_Materials).Concat(pointers.Values))
                {
                    if (ptr == null || !ptr.TryGet(out var mat)) continue;
                    var id = new SrRef(mat.assetsFile.fileName, mat.m_PathID);
                    if (string.IsNullOrEmpty(mat.m_Name) ||
                        (!names.TryAdd(mat.m_Name, id) && names[mat.m_Name] != id))
                        throw new InvalidDataException();
                }
            }
            for (int i = 0; i < skins.Length; i++)
                for (int j = 0; j < slots[i].Length; j++)
                    if (originals == null || skins[i].m_Materials[j].m_PathID == 0)
                        skins[i].m_Materials[j] = pointers[slots[i][j]];
        }
        if (pointers.Count == materials.Count)
        {
            Bind();
            return null;
        }
        if (materials.Count > MaxDependencyCabs || materials.Any(m => m.Id == 0) ||
            SrOffsets(index, materials.Select(m => m.Cab)) is not { } offsets) return null;
        var probe = index.LoadCleanOffsets(game, offsets, metadataOnly: true);
        try
        {
            foreach (var file in probe.assetsFileList.Where(f => SrLocated(index, f)))
            foreach (var info in file.m_Objects)
            {
                if ((ClassIDType)info.classID != ClassIDType.Material || !materials.Contains(new(file.fileName, info.m_PathID))) continue;
                var mat = new Material(new ObjectReader(file.reader, file, info, game));
                foreach (var (_, env) in mat.m_SavedProperties?.m_TexEnvs ?? [])
                    if (env.m_Texture is { m_PathID: not 0 }) textures.Add(Reference(file, env.m_Texture));
            }
        }
        finally { probe.Clear(); }
        if (materials.Count + textures.Count > MaxDependencyCabs) return null;
        foreach (var cab in textures.Select(t => t.Cab).Distinct())
            if (index.TryResolveCab(cab, out var locations) && locations.Count == 1)
                AddOffset(offsets, locations[0].fullPath, locations[0].offset);
        var manager = index.LoadCleanOffsets(game, offsets, metadataOnly: true);
        bool bound = false;
        try
        {
            foreach (var file in manager.assetsFileList.Where(f => SrLocated(index, f)))
            foreach (var info in file.m_Objects)
            {
                var key = new SrRef(file.fileName, info.m_PathID);
                if ((ClassIDType)info.classID == ClassIDType.Material && materials.Contains(key))
                {
                    file.AddObject(new Material(new ObjectReader(file.reader, file, info, game)));
                    if (originals == null || !pointers.ContainsKey(key))
                        pointers.Add(key, new PPtr<Material>(0, key.Id, file));
                }
                if ((ClassIDType)info.classID == ClassIDType.Texture2D && textures.Contains(key))
                    file.AddObject(loaded.GetValueOrDefault(key) ?? new Texture2D(new ObjectReader(file.reader, file, info, game)));
            }
            if (pointers.Count != materials.Count || pointers.Values.Any(p => !p.TryGet(out _))) return null;
            Bind();
            bound = true;
            return new SrAssets(manager);
        }
        finally { if (!bound) manager.Clear(); }
    }
}
