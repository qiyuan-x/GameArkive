namespace GameArkive.Bridge;

// 读取器路径检查与构建时注入的三个上游 I/O 入口。
public static class ReaderIo
{
    internal static void RejectLinks(string path)
    {
        for (string? p = path; p != null; p = Path.GetDirectoryName(p))
        {
            var attrs = new FileInfo(p).Attributes;
            if (attrs != (FileAttributes)(-1) && attrs.HasFlag(FileAttributes.ReparsePoint))
                throw new ArgumentException("路径被重定向。");
        }
    }

    // 上游只在读取密钥表时登记这两个类型。保留路由身份，不启用密钥。
    public static List<List<string>> ProfileNames() =>
        [["PGR_GLB_KR", "PGR_GLB_KR", ""], ["PGR_CN_JP_TW", "PGR_CN_JP_TW", ""]];

    public static FileStream CreateSpill(string path, FileMode mode, FileAccess access,
        FileShare share, int bufferSize, FileOptions options) =>
        new(Path.Combine(Path.GetTempPath(), Path.GetRandomFileName()), FileMode.CreateNew,
            FileAccess.ReadWrite, FileShare.None, bufferSize, FileOptions.DeleteOnClose);

    public static DirectoryInfo RejectLargeNode(string path) =>
        throw new InvalidDataException("单节点达到 Int32.MaxValue，禁止写入 _unpacked。");
}
