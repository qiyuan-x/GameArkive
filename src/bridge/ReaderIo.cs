namespace GameArkive.Bridge;

// 仅供构建时绑定到 AnimeStudio 的三个入口，参数及返回值与原调用点一致。
public static class ReaderIo
{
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
