using AnimeStudio;
using System.Text.RegularExpressions;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    private static readonly Regex SrAvatar = new(
        @"\A(?:Avatar_|NPC_Avatar_[A-Za-z]+_)(?<actor>[A-Za-z0-9_]+)_(?<look>\d{2})(?:_Render)?\z",
        RegexOptions.CultureInvariant);

    private static IEnumerable<(string path, SrRef asset)> SrContainer(SerializedFile file, Game game)
    {
        foreach (var obj in file.m_Objects.Where(o => (ClassIDType)o.classID == ClassIDType.AssetBundle))
        {
            if (obj.byteSize > 2 * 1024 * 1024) throw new InvalidDataException();
            var bundle = new AssetBundle(new ObjectReader(file.reader, file, obj, game));
            foreach (var (path, item) in bundle.m_Container)
                yield return (path, Reference(file, item.asset));
        }
    }

    // 反向边用于限制候选；同 Mesh 的另一个外观并不是当前角色的 Art。
    private static SrRef? SrArtRoot(Game game, CabMapLookup index, string meshCab, string path)
    {
        var users = index.Users(meshCab);
        if (users.Count == 0 || SrOffsets(index, users) is not { } offsets) return null;
        var manager = index.LoadCleanOffsets(game, offsets, metadataOnly: true);
        try
        {
            SrRef? found = null;
            foreach (string cab in users)
            {
                var file = manager.assetsFileList.Single(f => f.fileName == cab);
                if (!SrLocated(index, file)) return null;
                foreach (var entry in SrContainer(file, game))
                {
                    if (!entry.path.Equals(path, StringComparison.OrdinalIgnoreCase)) continue;
                    if (found != null || entry.asset.Cab != cab) return null;
                    found = entry.asset;
                }
            }
            return found;
        }
        finally { manager.Clear(); }
    }

    private static bool SrSameChange(SrChange source, SrChange art) =>
        source.Kind == art.Kind && source.States.Length == art.States.Length &&
        source.States.Zip(art.States).All(pair => pair.First.SequenceEqual(pair.Second));

    private static string[] SrBaseSlots(SrLoader source, SrLoader art, SkinnedMeshRenderer skin,
        SkinnedMeshRenderer other, string directory, Dictionary<string, SrRef> container)
    {
        var row = source.Changes.Single(r => r.Target == skin.m_PathID && r.Kind == 1);
        var check = art.Changes.Single(r => r.Target == other.m_PathID && r.Kind == 1);
        if (!SrSameChange(row, check) || row.States.Any(s => s.Length != skin.m_Materials.Count))
            throw new InvalidDataException();

        // 有换网格记录时，只承认实际网格在状态表中唯一对应的那一列。
        var meshRow = source.Changes.SingleOrDefault(r => r.Target == skin.m_PathID && r.Kind == 2);
        var artMesh = art.Changes.SingleOrDefault(r => r.Target == other.m_PathID && r.Kind == 2);
        if (meshRow != null)
        {
            if (artMesh == null || !SrSameChange(meshRow, artMesh) ||
                meshRow.States[0] is not [string path] || !path.StartsWith(directory + "Model/", StringComparison.OrdinalIgnoreCase) ||
                meshRow.States.Skip(1).Any(s => s is not [""]) ||
                !container.TryGetValue("assets/asbres/" + path, out var mesh) ||
                mesh != Reference(skin.assetsFile, skin.m_Mesh)) throw new InvalidDataException();
        }
        else if (artMesh != null || source.Option != 0) throw new InvalidDataException();

        // 只导出基础态；不在其他状态中搜索非空槽。角色和公共材质目录必须精确匹配。
        var paths = row.States[0];
        if (!paths.Any(p => p.StartsWith(directory + "Materials/", StringComparison.OrdinalIgnoreCase)) ||
            paths.Any(p => !(p.StartsWith(directory + "Materials/", StringComparison.OrdinalIgnoreCase) ||
                  p.StartsWith("Characters/Avatar/00_Common/Materials/", StringComparison.OrdinalIgnoreCase)) ||
                !p.EndsWith(".mat", StringComparison.OrdinalIgnoreCase) || p.Contains("..") || p.Contains('\\')))
            throw new InvalidDataException();
        return paths;
    }

    private static Dictionary<string, SrRef> SrCollection(Game game, CabMapLookup index,
        SerializedFile art, IEnumerable<string> common, HashSet<string> wanted)
    {
        // 仅查看同外观 Art 和已绑定的公共模板所在的两个小包。包内相邻不作为挂接证据。
        var sources = common.Append(art.originalPath).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        if (sources.Count > 2 || sources.Any(s => new FileInfo(s).Length > 16 * 1024 * 1024))
            throw new InvalidDataException();
        var manager = index.LoadCleanOffsets(game, [], sources, metadataOnly: true);
        try
        {
            var entries = new Dictionary<string, SrRef>(StringComparer.OrdinalIgnoreCase);
            if (manager.assetsFileList.Count > MaxDependencyCabs) throw new InvalidDataException();
            foreach (var file in manager.assetsFileList)
            foreach (var (path, asset) in SrContainer(file, game))
            {
                if (!wanted.Contains(path)) continue;
                if (asset.Cab != file.fileName || !SrLocated(index, file) || !entries.TryAdd(path, asset))
                    throw new InvalidDataException();
            }
            return entries;
        }
        finally { manager.Clear(); }
    }

    private static SrAssets? BindSrDynamic(GameObject root, Game game, CabMapLookup index)
    {
        if (game.Type != GameType.SR || SrAvatar.Match(root.m_Name) is not { Success: true } match) return null;
        try
        {
            var skins = ModelRenderers(root).OfType<SkinnedMeshRenderer>().ToArray();
            var empty = skins.Where(s => s.m_Mesh is { m_PathID: not 0 } &&
                s.m_Materials.Any(p => p is { m_FileID: 0, m_PathID: 0 })).ToArray();
            if (empty.Length == 0 || !SrLocated(index, root.assetsFile) ||
                SrController(root, game) is not { } source) return null;

            string actor = match.Groups["actor"].Value, look = match.Groups["look"].Value;
            string directory = $"Characters/Avatar/{actor}/Avatar_{look}/";
            string artName = $"Art_{actor}_{look}";
            string prefab = "assets/asbres/characters/characterprefabs/" +
                (root.m_Name.StartsWith("NPC_", StringComparison.Ordinal) ? "npc/" : "") +
                $"avatar/{actor}_{look}/{root.m_Name}.prefab";
            if (SrContainer(root.assetsFile, game).Single(e => e.path.Equals(prefab, StringComparison.OrdinalIgnoreCase)).asset
                != new SrRef(root.assetsFile.fileName, root.m_PathID)) return null;
            var body = skins.Single(s => s.m_GameObject.TryGet(out var go) && go.m_Name == "Body");
            if (!body.m_Mesh.TryGet(out var bodyMesh) || !SrLocated(index, bodyMesh.assetsFile) ||
                SrArtRoot(game, index, bodyMesh.assetsFile.fileName, $"assets/asbres/{directory}{artName}.prefab") is not { } artRef ||
                SrOffsets(index, [artRef.Cab]) is not { } offsets) return null;

            var manager = index.LoadCleanOffsets(game, offsets);
            try
            {
                var file = manager.assetsFileList.Single(f => f.fileName == artRef.Cab);
                var art = file.Objects.OfType<GameObject>().Single(g => g.m_PathID == artRef.Id);
                if (!SrLocated(index, file) || art.m_Name != artName || art.m_Transform?.m_Father.m_PathID != 0 ||
                    SrController(art, game) is not { Option: 0 } check || check.Flags != source.Flags) return null;
                var targets = empty.Where(s => source.Changes.Any(r => r.Target == s.m_PathID && r.Kind == 1)).ToArray();
                if (targets.Length == 0) return null;
                var wanted = source.Changes.Where(r => (r.Kind is 1 or 2) && targets.Any(s => s.m_PathID == r.Target))
                    .SelectMany(r => r.States[0]).Where(p => p.Length != 0)
                    .Select(p => "assets/asbres/" + p).ToHashSet(StringComparer.OrdinalIgnoreCase);
                var common = new List<string>();
                if (wanted.Any(p => p.StartsWith("assets/asbres/Characters/Avatar/00_Common/", StringComparison.OrdinalIgnoreCase)))
                {
                    var mask = skins.Single(s => s.m_GameObject.TryGet(out var go) && go.m_Name == "Face_Mask");
                    if (!mask.m_Materials.Single().TryGet(out var mat) || !SrLocated(index, mat.assetsFile)) return null;
                    common.Add(mat.assetsFile.originalPath);
                }
                var entries = SrCollection(game, index, file, common, wanted);
                var peers = ModelRenderers(art).OfType<SkinnedMeshRenderer>().ToArray();
                var slots = new SrRef[targets.Length][];
                for (int i = 0; i < targets.Length; i++)
                {
                    var skin = targets[i];
                    if (skin.assetsFile != root.assetsFile || !skin.m_GameObject.TryGet(out var owner) ||
                        !skin.m_Mesh.TryGet(out var mesh) || !SrLocated(index, mesh.assetsFile) ||
                        mesh.m_SubMeshes.Count != skin.m_Materials.Count) return null;
                    var other = peers.Single(r => r.assetsFile == file && r.m_GameObject.TryGet(out var node) &&
                        node.m_Name == owner.m_Name && Reference(file, r.m_Mesh) == Reference(skin.assetsFile, skin.m_Mesh));
                    if (skin.m_Bones.Count != other.m_Bones.Count || skin.m_Materials.Count != other.m_Materials.Count) return null;
                    var paths = SrBaseSlots(source, check, skin, other, directory, entries);
                    slots[i] = paths.Select(p => entries["assets/asbres/" + p]).ToArray();
                    for (int j = 0; j < slots[i].Length; j++)
                    foreach (var renderer in new[] { skin, other })
                    {
                        var ptr = renderer.m_Materials[j];
                        if (ptr == null || (ptr.m_PathID == 0 ? ptr.m_FileID != 0 :
                            Reference(renderer.assetsFile, ptr) != slots[i][j])) return null;
                    }
                }
                return LoadSrSlots(game, index, targets, slots, skins);
            }
            finally { manager.Clear(); }
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or InvalidOperationException or ArgumentException
                                  or IndexOutOfRangeException or OverflowException or KeyNotFoundException)
        {
            // 未核实全部槽时保持原指针，交给原有缺件诊断。
            return null;
        }
    }
}
