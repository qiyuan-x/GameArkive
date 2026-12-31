using AnimeStudio;
using System.Collections.Concurrent;
using System.Reflection;
using System.Text;
using CabEntries = System.Collections.Generic.Dictionary<string, System.Collections.Generic.List<(string fullPath, long offset)>>;
using CabTable = System.Collections.Generic.Dictionary<string, System.Collections.Generic.List<AnimeStudio.AssetsHelper.Entry>>;

namespace GameArkive.Bridge;

/// <summary>
/// 读取 CAB 名称、文件和偏移，优先使用 Persistent 热更新包。
/// 写表和偏移加载需要通过反射访问 AnimeStudio 的内部字段。
/// </summary>
internal sealed class CabMapLookup
{
    private readonly string _gameRoot;
    private readonly bool _trackUsers;
    private Dictionary<string, List<string>>? _users;
    private const int MaxUsers = 32;

    // 反向边只给出候选。超过上限时不取子集，否则可能误判为唯一。
    public IReadOnlyList<string> Users(string cab) =>
        _users != null && _users.TryGetValue(cab, out var users) && users.Count <= MaxUsers ? users : [];
    private CabEntries _entries = new(StringComparer.OrdinalIgnoreCase);

    private static readonly FieldInfo OffsetsField = AnimeStudioBindings.Field<Dictionary<string, HashSet<long>>>(
        typeof(AssetsHelper), "Offsets", BindingFlags.Static);
    private static readonly FieldInfo BaseFolderField = AnimeStudioBindings.Field<string>(
        typeof(AssetsHelper), "BaseFolder", BindingFlags.Static);
    private static readonly FieldInfo MapField = AnimeStudioBindings.Field<CabTable>(
        typeof(AssetsHelper), "CABMap", BindingFlags.Static);
    private static readonly Action<string> DumpMap = (typeof(AssetsHelper).GetMethod(
        "DumpCABMap", BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic, [typeof(string)])
        ?? throw new MissingMethodException(typeof(AssetsHelper).FullName, "DumpCABMap(string)"))
        .CreateDelegate<Action<string>>();
    private static readonly Func<string, bool> LoadMap = AssetsHelper.LoadCABMap;

    internal static void ValidateBindings()
    {
        if (OffsetsField.GetValue(null) is not Dictionary<string, HashSet<long>> ||
            MapField.GetValue(null) is not CabTable || BaseFolderField.GetValue(null) is not string ||
            DumpMap == null || LoadMap == null)
            throw new InvalidOperationException("AssetsHelper CABMap 绑定无效。");
        var entry = new AssetsHelper.Entry { Path = "test", Offset = 1, Dependencies = [] };
        if (entry.Path != "test" || entry.Offset != 1 || entry.Dependencies.Count != 0)
            throw new InvalidOperationException("AssetsHelper.Entry 绑定无效。");
    }

    public CabMapLookup(string gameRoot, string? mapBin) : this(gameRoot, mapBin, false) { }

    public CabMapLookup(string gameRoot, string? mapBin, bool trackUsers)
    {
        _gameRoot = gameRoot;
        _trackUsers = trackUsers;
        Load(mapBin);
    }

    public HashSet<string> StaleIndexSources { get; } = new(StringComparer.OrdinalIgnoreCase);
    public HashSet<string> MissingSources { get; } = new(StringComparer.OrdinalIgnoreCase);

    public void ResetDiagnostics()
    {
        StaleIndexSources.Clear();
        MissingSources.Clear();
    }

    public void RecordMissing(string path)
    {
        var relative = Path.GetRelativePath(_gameRoot, path).Replace('\\', '/');
        StaleIndexSources.Add(relative);
        MissingSources.Add(relative);
    }

    public void Load(string? mapBin)
    {
        if (mapBin == null) { Clear(); return; }
        using var stream = OpenMap(mapBin);
        var map = new CabEntries(StringComparer.OrdinalIgnoreCase);
        var users = _trackUsers ? new Dictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase) : null;
        ReadMap(stream, _gameRoot, map, users);
        _users = users;
        _entries = map; // 校验成功才替换，reload 失败时仍可使用旧表。
    }

    public void Clear()
    {
        _entries.Clear();
        _users = null;
        AssetsHelper.Clear();
    }

    private static FileStream OpenMap(string path) =>
        new(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20);

    private static readonly UTF8Encoding StrictUtf8 = new(false, true);

    // 增量加载只做校验，不再构造第二份完整索引。
    private static void ReadMap(FileStream fs, string rootDir, CabEntries? map,
        Dictionary<string, List<string>>? users = null)
    {
        using var br = new BinaryReader(fs, StrictUtf8, leaveOpen: true);
        int Count(int minBytes)
        {
            int count = br.ReadInt32();
            if (count < 0 || count > (fs.Length - fs.Position) / minBytes)
                throw new InvalidDataException("CABMap 计数越界。");
            return count;
        }

        int StringLength()
        {
            int length = br.Read7BitEncodedInt();
            if (length < 0 || length > 1 << 20 || length > fs.Length - fs.Position)
                throw new InvalidDataException("CABMap 字符串长度越界。");
            return length;
        }

        string ReadText()
        {
            int length = StringLength();
            Span<byte> bytes = length <= 256 ? stackalloc byte[length] : new byte[length];
            fs.ReadExactly(bytes);
            return StrictUtf8.GetString(bytes);
        }

        if (br.ReadByte() != 0xff || !br.ReadBytes(6).AsSpan().SequenceEqual("CABMAP"u8) || br.ReadUInt16() != 3)
            throw new InvalidDataException("CABMap 文件头或版本错误，仅支持 v3。");
        _ = ReadText(); // 表中旧根目录不参与寻址。
        int cabCount = Count(20);
        var pathPool = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        for (int i = 0; i < cabCount; i++)
        {
            var cabName = ReadText();
            int entryCount = Count(14);
            if (string.IsNullOrWhiteSpace(cabName) || entryCount == 0)
                throw new InvalidDataException("CABMap 缺少名称或位置。");
            var list = map == null ? null : new List<(string fullPath, long offset)>(Math.Min(entryCount, 4));
            for (int j = 0; j < entryCount; j++)
            {
                var relPath = ReadText();
                var offset = br.ReadInt64();
                int depCount = Count(1);
                for (int k = 0; k < depCount; k++)
                {
                    if (users == null) { fs.Seek(StringLength(), SeekOrigin.Current); continue; }
                    var dependency = ReadText();
                    if (!users.TryGetValue(dependency, out var parents))
                        users[dependency] = parents = [];
                    if (parents.Count <= MaxUsers && (parents.Count == 0 || parents[^1] != cabName))
                        parents.Add(cabName);
                }

                if (!pathPool.TryGetValue(relPath, out var fullPath))
                {
                    fullPath = ResolvePath(rootDir, relPath);
                    pathPool.Add(relPath, fullPath);
                }
                list?.Add((fullPath, offset));
            }

            if (map == null || list == null) continue;
            if (list.Count > 1)
            {
                list.Sort((a, b) =>
                {
                    bool ap = a.fullPath.Contains("Persistent", StringComparison.OrdinalIgnoreCase);
                    bool bp = b.fullPath.Contains("Persistent", StringComparison.OrdinalIgnoreCase);
                    var byType = bp.CompareTo(ap);
                    if (byType != 0) return byType;
                    var byPath = StringComparer.OrdinalIgnoreCase.Compare(a.fullPath, b.fullPath);
                    return byPath != 0 ? byPath : a.offset.CompareTo(b.offset);
                });
            }
            if (!map.TryAdd(cabName, list))
                throw new InvalidDataException($"CABMap 名称重复：{cabName}");
        }
        if (fs.Position != fs.Length)
            throw new InvalidDataException("CABMap 包含尾部数据。");
    }

    internal static string ResolvePath(string root, string relative)
    {
        var parts = relative.Split('/', '\\');
        if (Path.IsPathRooted(relative) || relative.Contains(':') ||
            parts.Any(part => part.TrimEnd(' ') is "" or "." or ".."))
            throw new InvalidDataException($"CABMap 路径不在游戏目录内：{relative}");
        var current = root;
        foreach (var part in parts)
        {
            current = Path.Combine(current, part);
            // 旧索引允许热更新包已消失，但不能通过目录联接或符号链接越界。
            var attributes = new FileInfo(current).Attributes;
            if (attributes == (FileAttributes)(-1)) break;
            if (attributes.HasFlag(FileAttributes.ReparsePoint))
                throw new InvalidDataException($"CABMap 路径被重定向：{relative}");
        }
        return Path.GetFullPath(relative, root);
    }

    internal static bool Matches(SerializedFile file, string? source, string? cab) =>
        (string.IsNullOrEmpty(source) ||
         string.Equals(file.originalPath, source, StringComparison.OrdinalIgnoreCase) ||
         string.Equals(file.fullName, source, StringComparison.OrdinalIgnoreCase)) &&
        (string.IsNullOrEmpty(cab) || string.Equals(file.fileName, cab, StringComparison.OrdinalIgnoreCase));

    public bool TryResolveObject(Game game, string cab, long id, Type type,
        out (string fullPath, long offset) location)
    {
        location = default;
        if (!TryResolveCab(cab, out var records))
        {
            MissingSources.Add(cab);
            return false;
        }
        var original = _entries.TryGetValue(cab, out var all) ? all : _entries[Path.GetFileName(cab)];
        location = records[0];
        if (original[0] == location) return true;

        // 首选包缺失时只接受包含目标 CAB、PathID 和对象类型的回退包。
        var check = LoadCleanOffsets(game, new[] { location });
        try
        {
            var source = location.fullPath;
            if (check.assetsFileList.Any(f => Matches(f, source, Path.GetFileName(cab)) &&
                    f.Objects.Any(o => o.m_PathID == id && type.IsInstanceOfType(o)))) return true;
            MissingSources.Add(cab);
            return false;
        }
        finally { check.Clear(); }
    }

    public bool TryResolveCab(string cabName, out List<(string fullPath, long offset)> records)
    {
        records = [];
        if (string.IsNullOrWhiteSpace(cabName)) return false;
        if (!_entries.TryGetValue(cabName, out var found) &&
            !_entries.TryGetValue(Path.GetFileName(cabName), out found)) return false;
        // 不改索引本身，热更新过程中包可能消失或重新出现。
        foreach (var record in found)
        {
            if (File.Exists(record.fullPath)) records.Add(record);
            else RecordMissing(record.fullPath);
        }
        return records.Count > 0;
    }

    /// <summary>
    /// 在全新 AssetsManager 上一次性加载全部指定 (fullPath, offset) 集合。
    /// </summary>
    public AssetsManager LoadCleanOffsets(Game game, Dictionary<string, HashSet<long>> offsetsByFile,
        List<string>? wholeFiles = null, bool metadataOnly = false)
    {
        var mgr = new AssetsManager { Game = game, Silent = true, SkipProcess = metadataOnly, ResolveDependencies = false };
        // 已通过整包找到的源文件不再使用之前失败的偏移；外部依赖仍按偏移加载。
        var validFiles = wholeFiles?.Where(File.Exists).Distinct(StringComparer.OrdinalIgnoreCase).ToList()
            ?? new List<string>(offsetsByFile.Count);

        AssetsHelper.ClearOffsets();
        var offsetsDict = (Dictionary<string, HashSet<long>>)OffsetsField.GetValue(null)!;
        foreach (var kv in offsetsByFile)
        {
            if (kv.Value.Count == 0) continue;
            if (!File.Exists(kv.Key)) { RecordMissing(kv.Key); continue; }
            if (wholeFiles != null && wholeFiles.Contains(kv.Key, StringComparer.OrdinalIgnoreCase)) continue;
            offsetsDict[kv.Key] = new HashSet<long>(kv.Value);
            validFiles.Add(kv.Key);
        }

        if (validFiles.Count > 0)
        {
            try
            {
                mgr.LoadFiles(validFiles.ToArray(), mergeSplitAssets: false);
            }
            finally
            {
                AssetsHelper.ClearOffsets();
            }
        }
        return mgr;
    }

    public AssetsManager LoadCleanOffsets(Game game, IEnumerable<(string fullPath, long offset)> entries)
    {
        var byFile = new Dictionary<string, HashSet<long>>(StringComparer.OrdinalIgnoreCase);
        foreach (var (fullPath, offset) in entries)
        {
            if (offset < 0 || string.IsNullOrWhiteSpace(fullPath)) continue;
            var norm = Path.GetFullPath(fullPath);
            if (!File.Exists(norm)) { RecordMissing(norm); continue; }
            if (!byFile.TryGetValue(norm, out var set))
                byFile[norm] = set = new HashSet<long>();
            set.Add(offset);
        }
        return LoadCleanOffsets(game, byFile);
    }

    public AssetsManager LoadCleanWholeFiles(Game game, params string[] files)
    {
        var mgr = new AssetsManager { Game = game, Silent = true, ResolveDependencies = false };
        var valid = files
            .Where(f => !string.IsNullOrWhiteSpace(f) && File.Exists(f))
            .Select(Path.GetFullPath)
            .Distinct(StringComparer.OrdinalIgnoreCase)
            .ToArray();
        if (valid.Length > 0)
        {
            AssetsHelper.ClearOffsets();
            mgr.LoadFiles(valid, mergeSplitAssets: false);
        }
        return mgr;
    }

    public static void WriteCabMap(
        string sourceRoot,
        string outputDir,
        string mapName,
        string? existingMapBin,
        HashSet<string> removeRelPaths,
        ConcurrentBag<ScannedCab> newCabs)
    {
        AssetsHelper.Clear();
        var previousDirectory = Directory.GetCurrentDirectory();
        try
        {
            if (existingMapBin != null)
            {
                // 持有 FileShare.Read 到上游读取结束，防止两次读取之间被替换。
                using var stream = OpenMap(existingMapBin);
                ReadMap(stream, sourceRoot, null);
                if (!LoadMap(existingMapBin))
                    throw new InvalidDataException("AssetsHelper.LoadCABMap 返回 false，已停止增量写表。");
            }

            var map = (CabTable)MapField.GetValue(null)!;
            if (removeRelPaths.Count > 0)
            {
                foreach (var (name, locations) in map)
                {
                    locations.RemoveAll(item => removeRelPaths.Contains(item.Path.Replace('/', Path.DirectorySeparatorChar)));
                    if (locations.Count == 0) map.Remove(name);
                }
            }

            BaseFolderField.SetValue(null, sourceRoot);
            foreach (var cab in newCabs)
            {
                if (!map.TryGetValue(cab.CabName, out var list))
                    map.Add(cab.CabName, list = []);
                list.Add(new AssetsHelper.Entry { Path = cab.RelPath, Offset = cab.Offset, Dependencies = cab.Dependencies });
            }

            Directory.SetCurrentDirectory(outputDir);
            DumpMap(mapName);
        }
        finally
        {
            Directory.SetCurrentDirectory(previousDirectory);
            AssetsHelper.Clear();
        }
    }
}
