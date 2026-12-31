using System.Reflection;

namespace GameArkive.Bridge;

internal static class AnimeStudioBindings
{
    internal static FieldInfo Field<T>(Type owner, string name, BindingFlags scope)
    {
        var field = owner.GetField(name, scope | BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.DeclaredOnly);
        if (field == null || field.FieldType != typeof(T) || field.IsInitOnly || field.IsLiteral)
            throw new MissingFieldException(owner.FullName, $"{name}: {typeof(T)}");
        return field;
    }
}
