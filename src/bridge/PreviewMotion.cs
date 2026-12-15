using AnimeStudio;
using System.Text.Json;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    // 只供本地预览：GRM1 + 描述表字节数 + UTF-8 描述表（4 字节对齐）+ 各轨的时间、值。
    // 直接传递转换后的局部四元数，避免 FBX 欧拉角往返和重复构建模型。
    private static void WritePreviewMotion(string file, ImportedKeyframedAnimation clip)
    {
        var tracks = new List<object>();
        using var data = new MemoryStream();
        using var writer = new BinaryWriter(data);

        void Add<T>(string node, string kind, List<ImportedKeyframe<T>> keys, Action<T> write, string? channel = null)
        {
            if (keys.Count == 0) return;
            // 常量轨只保留首尾，不能删掉最后一帧，否则会缩短循环时长。
            bool constant = keys.Count > 2 && keys.TrueForAll(k => EqualityComparer<T>.Default.Equals(k.value, keys[0].value));
            tracks.Add(new { node, kind, count = constant ? 2 : keys.Count, channel });
            if (constant)
            {
                writer.Write(keys[0].time);
                writer.Write(keys[^1].time);
                write(keys[0].value);
                write(keys[^1].value);
                return;
            }
            foreach (var key in keys) writer.Write(key.time);
            foreach (var key in keys) write(key.value);
        }

        void Vector(Vector3 v) { writer.Write(v.X); writer.Write(v.Y); writer.Write(v.Z); }
        void Rotation(Quaternion q) { writer.Write(q.X); writer.Write(q.Y); writer.Write(q.Z); writer.Write(q.W); }

        foreach (var track in clip.TrackList)
        {
            if (string.IsNullOrEmpty(track.Path)) continue;
            var name = track.Path[(track.Path.LastIndexOf('/') + 1)..];
            Add(name, "position", track.Translations, Vector);
            Add(name, "scale", track.Scalings, Vector);
            if (track.Rotations.Count != 0) Add(name, "quaternion", track.Rotations, Rotation);
            else Add(name, "euler", track.EulerRotations, Vector);
            if (track.BlendShape is { } shape)
                Add(name, "morph", shape.Keyframes, writer.Write, shape.ChannelName);
        }
        if (tracks.Count == 0) throw new InvalidOperationException("所选动作没有可播放的轨道。");

        var header = JsonSerializer.SerializeToUtf8Bytes(tracks);
        using var output = new BinaryWriter(File.Create(file));
        output.Write("GRM1"u8);
        output.Write(header.Length);
        output.Write(header);
        while (output.BaseStream.Position % 4 != 0) output.Write((byte)0);
        data.WriteTo(output.BaseStream);
    }
}
