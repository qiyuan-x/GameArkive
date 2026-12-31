using AnimeStudio;
using System.Text;

namespace GameArkive.Bridge;

// 只检查当前模型子树的组件引用。不加载 Mesh、材质、动画或贴图。
internal sealed class ModelMeshIndex(SerializedFile file, Game game, CompiledAuxMeshSpec aux)
{
    private readonly Dictionary<long, ObjectInfo> objects = file.m_Objects.ToDictionary(x => x.m_PathID);
    private ObjectReader Reader(ObjectInfo info) => new(file.reader, file, info, game);

    public (string Status, string[]? Keys) Inspect(ObjectInfo root)
    {
        try
        {
            bool confirmed = false, external = false;
            HashSet<string>? keys = null;
            var pending = new Stack<long>();
            var seen = new HashSet<long>();
            pending.Push(root.m_PathID);
            while (pending.TryPop(out var id))
            {
                if (!seen.Add(id)) continue;
                var obj = objects[id];
                switch ((ClassIDType)obj.classID)
                {
                    case ClassIDType.GameObject:
                        var go = new GameObject(Reader(obj));
                        bool renderer = false, separate = false;
                        PPtr<Mesh>? filterMesh = null;
                        foreach (var ptr in go.m_Components)
                        {
                            if (ptr.m_PathID == 0) continue;
                            // 跨文件组件或子树需要在加载依赖后才能判断，不能当作空壳。
                            if (ptr.m_FileID != 0) { external = true; continue; }
                            var component = objects[ptr.m_PathID];
                            switch ((ClassIDType)component.classID)
                            {
                                case ClassIDType.Transform:
                                case ClassIDType.RectTransform:
                                    pending.Push(ptr.m_PathID);
                                    break;
                                case ClassIDType.SkinnedMeshRenderer:
                                    if (!InspectMesh(new SkinnedMeshRenderer(Reader(component)).m_Mesh)) separate = true;
                                    break;
                                case ClassIDType.MeshRenderer:
                                    renderer = true;
                                    break;
                                case ClassIDType.MeshFilter:
                                    filterMesh = new MeshFilter(Reader(component)).m_Mesh;
                                    break;
                            }
                        }
                        if (renderer && filterMesh != null && !InspectMesh(filterMesh)) separate = true;
                        if (aux.Enabled && separate)
                        {
                            keys ??= new(StringComparer.OrdinalIgnoreCase);
                            var key = SeparateMeshKey(go);
                            // 没有显式路径时，读取器只会按父模型的子节点名补网格。
                            // 空的独立 Renderer 不能因为和整套角色同名就充当完整模型。
                            if (key == null && id != root.m_PathID) key = aux.ExtractKey(go.m_Name);
                            if (key != null) keys.Add(key);
                        }
                        break;
                    case ClassIDType.Transform:
                    case ClassIDType.RectTransform:
                        var transform = new Transform(Reader(obj));
                        if (transform.m_GameObject.m_FileID != 0) external = true;
                        else pending.Push(transform.m_GameObject.m_PathID);
                        foreach (var child in transform.m_Children)
                        {
                            if (child.m_PathID == 0) continue;
                            if (child.m_FileID != 0) external = true;
                            else pending.Push(child.m_PathID);
                        }
                        break;
                    default:
                        return ("unknown", null);
                }
                if (confirmed && !aux.Enabled) break;
            }
            var meshKeys = keys is { Count: > 0 } ? keys.Order(StringComparer.Ordinal).ToArray() : null;
            return (confirmed ? "confirmed" : external ? "external" : meshKeys != null ? "separate" : "empty", meshKeys);

            bool InspectMesh(PPtr<Mesh>? mesh)
            {
                if (mesh == null || mesh.m_PathID == 0) return false;
                if (mesh.m_FileID != 0) external = true;
                else if (objects.TryGetValue(mesh.m_PathID, out var target) && (ClassIDType)target.classID == ClassIDType.Mesh)
                    confirmed = true;
                else return false;
                return true;
            }
        }
        catch (Exception ex) when (ex is IOException or KeyNotFoundException or ArgumentException
                                  or InvalidOperationException or IndexOutOfRangeException or OverflowException)
        {
            // 保留 unknown 诊断，但不能把解析异常的包发布为完整结果。
            Logger.Error($"模型 {root.m_PathID} 网格元数据读取失败：{ex.Message}");
            return ("unknown", null);
        }
    }

    // 分离网格优先使用组件记录的首个 .mesh 文件名。不同外观、敌人和 NPC 会共用同一套网格。
    private string? SeparateMeshKey(GameObject go)
    {
        foreach (var ptr in go.m_Components)
        {
            if (ptr.m_FileID != 0 || !objects.TryGetValue(ptr.m_PathID, out var info) ||
                (ClassIDType)info.classID != ClassIDType.MonoBehaviour || info.byteSize > 65536) continue;
            file.reader.Position = info.byteStart;
            var data = file.reader.ReadBytes((int)info.byteSize).AsSpan();
            var end = data.IndexOf(".mesh"u8);
            if (end <= 0) continue;
            var start = data[..end].LastIndexOfAny((byte)'/', (byte)'\\') + 1;
            if (start > 0 && end - start is > 0 and <= 512 &&
                aux.ExtractKey(Encoding.UTF8.GetString(data[start..end])) is { } key) return key;
        }
        return null;
    }
}
