using AnimeStudio;

namespace GameArkive.Bridge;

// 先读取通用动画；仅在对应格式下使用专用兼容逻辑。
internal static class AnimationReader
{
    public static AnimationClip? TryFindOrReadClip(AssetsManager mgr, string clipPath, long clipId)
    {
        // 1) 优先查找原生已成功反序列化的 AnimationClip
        var existing = mgr.assetsFileList
            .SelectMany(f => f.Objects)
            .OfType<AnimationClip>()
            .Where(o => o.m_PathID == clipId)
            .ToList();
        if (existing.Count > 0)
        {
            var exact = existing.FirstOrDefault(o =>
                string.Equals(o.assetsFile.originalPath, clipPath, StringComparison.OrdinalIgnoreCase) ||
                string.Equals(o.assetsFile.fullName, clipPath, StringComparison.OrdinalIgnoreCase));
            var hit = exact ?? existing[0];
            if (mgr.Game != null && mgr.Game.Type.IsSRGroup())
                SrAnimationReader.EnsureAlignedSrAcl(hit);
            return hit;
        }

        return mgr.Game != null && mgr.Game.Type.IsSRGroup()
            ? SrAnimationReader.TryReadMissingClip(mgr, clipPath, clipId)
            : null;
    }

    public static AnimationClip? TryFallback(SerializedFile file, ObjectInfo info, Game game) =>
        game.Type.IsSRGroup() ? SrAnimationReader.TryParseSr47Clip(file, info, game) : null;
}
