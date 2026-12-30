"""绝区零的材质清单。空后缀是第一个分区，2～5 是其余四个分区。"""

MATERIAL_VERSION = 4
SUFFIXES = ("", "2", "3", "4", "5")
TEXTURE_SLOTS = (
    "_LightTex", "_OtherDataTex", "_OtherDataTex2", "_FaceMap",
    *("_MatCapTex" + suffix for suffix in SUFFIXES),
)
DIFFUSE_SLOTS = ("_MainTex", "_BaseMap", "_AlbedoMap")
NON_DIFFUSE_PATTERNS = (
    r"LightTex|OtherDataTex|FaceMap|LightMap|Matcap|Ramp|ValuesLUT|ExpressionMap|Stockings?|_ILM",
)
MATERIAL_PROPERTIES = (
    "_EyeShadowColor", "_SpecIntensity",
    "_Color", "_SkinMatId", "_HairMatId", "_HairMatId2", "_BumpScale", "_Glossiness",
    "_NoseLineHoriDisp", "_NoseLineLkDnDisp", "_AlbedoSmoothness", "_OutlineWidth",
    "_MatCap", "_UseMatCapMask", "_Emission", "_EmissionIntensity",
    *(prop + suffix for prop in (
        "_ShallowColor", "_ShadowColor", "_SpecularColor", "_SpecularRange",
        "_MatCapColorTint", "_MatCapColorBurst", "_MatCapAlphaBurst", "_MatCapBlendMode",
        "_OutlineColor", "_EmissionColor",
    ) for suffix in SUFFIXES),
)
