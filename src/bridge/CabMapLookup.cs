using AnimeStudio;
using System.Collections.Concurrent;
using System.Reflection;

namespace GameArkive.Bridge;

/// <summary>
/// 读取 CAB 名称、文件和偏移，优先使用 Persistent 热更新包。
/// 写表和偏移加载需要通过反射访问 AnimeStudio 的内部字段。
/// </summary>
internal sealed class CabMapLookup
{
    private readonly string _gameRoot;
    private string? _mapBin;
    private bool _loaded;
    private Dictionary<string, List<(string fullPath, long offset)>> _entries = new(StringComparer.OrdinalIgnoreCase);

    private readonly FieldInfo _offsetsField;

    public CabMapLookup(string gameRoot, string? mapBin)
    {
        _gameRoot = gameRoot;
        _mapBin = mapBin;
        const BindingFlags staticFlags = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static;
        _offsetsField = typeof(AssetsHelper).GetField("Offsets", staticFlags)!;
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

    public bool IsLoaded => _loaded;
    public int Count => _entries.Count;

    public void Load(string? mapBin)
    {
        _mapBin = mapBin;
        Clear();
        EnsureLoaded();
    }

    public void Clear()
    {
        _loaded = false;
        _entries.Clear();
        AssetsHelper.Clear();
    }

    public void EnsureLoaded()
    {
        if (_loaded || string.IsNullOrEmpty(_mapBin) || !File.Exists(_mapBin)) return;

        var pathPool = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        using var fs = new FileStream(_mapBin, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20);
        using var br = new BinaryReader(fs);

        if (fs.Length < 16)
        {
            _loaded = true;
            return;
        }
        br.ReadBytes(9);
        var binBaseFolder = br.ReadString();
        var rootDir = !string.IsNullOrWhiteSpace(_gameRoot) ? _gameRoot : binBaseFolder;
        var cabCount = br.ReadInt32();
        var map = new Dictionary<string, List<(string fullPath, long offset)>>(Math.Max(16, cabCount), StringComparer.OrdinalIgnoreCase);

        for (int i = 0; i < cabCount; i++)
        {
            var cabName = br.ReadString();
            var entryCount = br.ReadInt32();
            var list = new List<(string fullPath, long offset)>(Math.Max(1, entryCount));
            for (int j = 0; j < entryCount; j++)
            {
                var relPath = br.ReadString();
                var offset = br.ReadInt64();
                var depCount = br.ReadInt32();
                for (int k = 0; k < depCount; k++)
                {
                    var len = br.Read7BitEncodedInt();
                    if (len > 0) fs.Seek(len, SeekOrigin.Current);
                }

                if (!pathPool.TryGetValue(relPath, out var fullPath))
                {
                    var normRel = relPath.Replace('/', Path.DirectorySeparatorChar);
                    fullPath = Path.IsPathRooted(normRel)
                        ? Path.GetFullPath(normRel)
                        : Path.GetFullPath(Path.Combine(rootDir, normRel));
                    pathPool[relPath] = fullPath;
                }
                list.Add((fullPath, offset));
            }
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
            if (list.Count > 0)
                map[cabName] = list;
        }

        _entries = map;
        _loaded = true;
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
        EnsureLoaded();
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
        var offsetsDict = (Dictionary<string, HashSet<long>>)_offsetsField.GetValue(null)!;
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
        var helperType = typeof(AssetsHelper);
        var entryType = helperType.GetNestedType("Entry", BindingFlags.Public | BindingFlags.NonPublic)!;
        var baseField = helperType.GetField("BaseFolder", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static)!;
        var mapField = helperType.GetField("CABMap", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static)!;
        var dumpMethod = helperType.GetMethod("DumpCABMap", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static)!;
        var loadMethod = helperType.GetMethod("LoadCABMap", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, [typeof(string)], null);
        var pPath = entryType.GetProperty("Path")!;
        var pOffset = entryType.GetProperty("Offset")!;
        var pDeps = entryType.GetProperty("Dependencies")!;

        AssetsHelper.Clear();

        if (existingMapBin != null && File.Exists(existingMapBin))
        {
            if (loadMethod != null)
            {
                loadMethod.Invoke(null, [existingMapBin]);
            }
            else
            {
                var prevDir = Directory.GetCurrentDirectory();
                try
                {
                    Directory.SetCurrentDirectory(Directory.GetParent(Path.GetDirectoryName(existingMapBin)!)!.FullName);
                    AssetsHelper.LoadCABMapInternal(Path.GetFileNameWithoutExtension(existingMapBin));
                }
                finally
                {
                    Directory.SetCurrentDirectory(prevDir);
                }
            }

            if (removeRelPaths.Count > 0)
            {
                var oldMap = (System.Collections.IDictionary)mapField.GetValue(null)!;
                var emptyKeys = new List<object>();
                foreach (System.Collections.DictionaryEntry kv in oldMap)
                {
                    var list = (System.Collections.IList)kv.Value!;
                    for (int i = list.Count - 1; i >= 0; i--)
                    {
                        var itemPath = ((string?)pPath.GetValue(list[i]) ?? "").Replace('/', Path.DirectorySeparatorChar);
                        if (removeRelPaths.Contains(itemPath)) list.RemoveAt(i);
                    }
                    if (list.Count == 0) emptyKeys.Add(kv.Key);
                }
                foreach (var key in emptyKeys) oldMap.Remove(key);
            }
        }

        baseField.SetValue(null, sourceRoot);
        var mapObj = mapField.GetValue(null)!;
        var tryGet = mapObj.GetType().GetMethod("TryGetValue")!;
        var addMap = mapObj.GetType().GetMethod("Add")!;
        var listType = typeof(List<>).MakeGenericType(entryType);
        var addList = listType.GetMethod("Add")!;

        foreach (var cab in newCabs)
        {
            var entry = Activator.CreateInstance(entryType)!;
            pPath.SetValue(entry, cab.RelPath);
            pOffset.SetValue(entry, cab.Offset);
            pDeps.SetValue(entry, cab.Dependencies);
            object[] argsArr = [cab.CabName, null!];
            if (!(bool)tryGet.Invoke(mapObj, argsArr)!)
            {
                var list = Activator.CreateInstance(listType)!;
                addList.Invoke(list, [entry]);
                addMap.Invoke(mapObj, [cab.CabName, list]);
            }
            else
            {
                addList.Invoke(argsArr[1], [entry]);
            }
        }

        Directory.SetCurrentDirectory(outputDir);
        dumpMethod.Invoke(null, [mapName]);
        AssetsHelper.Clear();
    }
}
