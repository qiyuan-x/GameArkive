using AnimeStudio;
using System.Text;

namespace GameArkive.Bridge;

// 4.8 的共享包包含数百个 Shader，整包反序列化会卡在非标准程序段。
// 按材质指针只读目标对象中长度前缀对齐的 CRP 名称，不展开 GPU 程序。
internal static class SrShaderNames
{
    public static Dictionary<(string, long), string> Read(Game game, CabMapLookup index,
        IEnumerable<(string cab, long id)> references)
    {
        var names = new Dictionary<(string, long), string>();
        foreach (var group in references.Where(r => r.cab.Length > 0).GroupBy(r => r.cab))
        {
            if (!index.TryResolveCab(group.Key, out var records)) continue;
            var source = records[0];
            var ids = group.Select(r => r.id).ToHashSet();
            var manager = index.LoadCleanOffsets(game, new Dictionary<string, HashSet<long>>
                { [source.fullPath] = [source.offset] }, metadataOnly: true);
            try
            {
                foreach (var file in manager.assetsFileList.Where(f => CabMapLookup.Matches(f, source.fullPath, Path.GetFileName(group.Key))))
                foreach (var obj in file.m_Objects)
                {
                    if ((ClassIDType)obj.classID != ClassIDType.Shader || !ids.Contains(obj.m_PathID)) continue;
                    var reader = new ObjectReader(file.reader, file, obj, game);
                    reader.Reset();
                    var data = reader.ReadBytes((int)Math.Min(obj.byteSize, 4 * 1024 * 1024));
                    int start = data.AsSpan().IndexOf("miHoYo/CRP_"u8);
                    // SR 的空效果材质也有真实 Shader，但名称不带 CRP_。只接受完整的对齐字符串。
                    if (start < 0 && game.Type == GameType.SR)
                    {
                        var empty = "miHoYo/Empty Default Shader"u8;
                        start = data.AsSpan().IndexOf(empty);
                        if (start < 4 || BitConverter.ToInt32(data, start - 4) != empty.Length) continue;
                    }
                    if (start < 4 || start % 4 != 0) continue;
                    int length = BitConverter.ToInt32(data, start - 4);
                    if (length is < 12 or > 256 || start + length > data.Length) continue;
                    names[(group.Key, obj.m_PathID)] = Encoding.UTF8.GetString(data, start, length);
                }
            }
            finally { manager.Clear(); }
        }
        return names;
    }
}
