using AnimeStudio;

namespace GameArkive.Bridge;

// 先读取通用动画；仅在对应格式下使用专用兼容逻辑。
internal static class AnimationReader
{
    public static AnimationClip? TryFindOrReadClip(AssetsManager mgr, string clipPath, long clipId, string? cab)
    {
        var clip = mgr.assetsFileList.Where(f => CabMapLookup.Matches(f, clipPath, cab))
            .SelectMany(f => f.Objects).OfType<AnimationClip>().FirstOrDefault(o => o.m_PathID == clipId);
        if (clip != null) return clip;
        return mgr.Game != null && mgr.Game.Type.IsSRGroup()
            ? SrAnimationReader.TryReadMissingClip(mgr, clipPath, clipId, cab)
            : null;
    }

    public static AnimationClip? TryFallback(SerializedFile file, ObjectInfo info, Game game) =>
        game.Type.IsSRGroup() ? SrAnimationReader.TryParseSr47Clip(file, info, game) : null;
}
