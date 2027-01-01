using AnimeStudio;
using System.Text;

namespace GameArkive.Bridge;

internal static partial class ServeEngine
{
    // ComponentAssetLoader: 本地组件指针、属性、状态数组、每个状态的有序值。
    private sealed record SrChange(long Target, int Kind, string[][] States);
    private sealed record SrLoader(int Flags, int Option, SrChange[] Changes);
    private static readonly UTF8Encoding SrPathEncoding = new(false, true);

    private static SrLoader ReadSrLoader(byte[] data)
    {
        using var input = new BinaryReader(new MemoryStream(data, false));
        int Count(int max)
        {
            int count = input.ReadInt32();
            return count >= 0 && count <= max ? count : throw new InvalidDataException();
        }
        string Value()
        {
            int size = Count(512);
            var bytes = input.ReadBytes(size);
            if (bytes.Length != size) throw new EndOfStreamException();
            input.BaseStream.Position = (input.BaseStream.Position + 3) & ~3L;
            return SrPathEncoding.GetString(bytes);
        }

        input.BaseStream.Position = 32;
        int flags = input.ReadInt32(), option = Count(1);
        if (flags is not (9 or 25)) throw new InvalidDataException();
        var changes = new SrChange[Count(64)];
        for (int i = 0; i < changes.Length; i++)
        {
            if (input.ReadInt32() != 0) throw new InvalidDataException();
            long id = input.ReadInt64();
            int kind = input.ReadInt32();
            int count = Count(3);
            if (kind is not (1 or 2 or 4 or 5) || count < 2 ||
                (i > 0 && count != changes[0].States.Length)) throw new InvalidDataException();
            var states = new string[count][];
            for (int j = 0; j < count; j++)
            {
                var slots = new string[Count(32)];
                for (int k = 0; k < slots.Length; k++) slots[k] = Value();
                states[j] = slots;
            }
            changes[i] = new(id, kind, states);
        }
        if (input.ReadInt32() != 0 || input.BaseStream.Position != data.Length)
            throw new InvalidDataException();
        return new(flags, option, changes);
    }

    private static SrLoader? SrController(GameObject root, Game game)
    {
        var file = root.assetsFile;
        var owners = new HashSet<GameObject>();
        foreach (var go in file.Objects.OfType<GameObject>().Where(o => o.m_Name == root.m_Name))
        {
            var current = go;
            for (int depth = 0; depth <= 16; depth++)
            {
                if (current == root) { owners.Add(go); break; }
                if (current.m_Transform?.m_Father is not { m_FileID: 0 } parent ||
                    !parent.TryGet(out var tr) || !tr.m_GameObject.TryGet(out current)) break;
            }
        }
        SrLoader? loader = null;
        foreach (var o in file.m_Objects)
        {
            if ((ClassIDType)o.classID != ClassIDType.MonoBehaviour || o.byteSize < 32) continue;
            var owner = owners.SingleOrDefault(g => g.m_Components.Any(p => p.m_FileID == 0 && p.m_PathID == o.m_PathID));
            if (owner == null) continue;
            var reader = new ObjectReader(file.reader, file, o, game);
            reader.Reset();
            if (reader.ReadInt32() != 0 || reader.ReadInt64() != owner.m_PathID ||
                reader.ReadInt32() != 1 || reader.ReadInt32() != 0) continue;
            long id = reader.ReadInt64();
            var info = file.m_Objects.SingleOrDefault(x => x.m_PathID == id && (ClassIDType)x.classID == ClassIDType.MonoScript);
            if (info == null) continue;
            var script = new MonoScript(new ObjectReader(file.reader, file, info, game));
            if (script.m_Namespace != "RPG.Client" || script.m_ClassName != "ComponentAssetLoader") continue;
            if (loader != null || o.byteSize > 16384) throw new InvalidDataException();
            reader.Reset();
            var bytes = reader.ReadBytes((int)o.byteSize);
            if (bytes.Length != o.byteSize || BitConverter.ToInt32(bytes, 28) != 0) throw new InvalidDataException();
            loader = ReadSrLoader(bytes);
        }
        return loader;
    }
}
