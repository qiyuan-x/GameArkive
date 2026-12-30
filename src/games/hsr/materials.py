"""星穹铁道 4.8：清单使用序列化槽名，不使用贴图文件名。"""

MATERIAL_VERSION = 1
DIFFUSE_SLOTS = ("_MainTex", "_BaseMap", "_AlbedoMap")
TEXTURE_SLOTS = (
    *DIFFUSE_SLOTS, "_LightMap", "_DiffuseRampMultiTex", "_DiffuseCoolRampMultiTex",
    "_MaterialValuesPackLUT", "_StockRangeTex", "_FaceMap", "_FaceExpression",
    "_NormalMap", "_MatCapTex", "_MatCapMaskTex", "_MaskTex",
)
NON_DIFFUSE_PATTERNS = (
    r"Values(?:Pack)?LUT|FaceMap|Face_?Expression|ExpressionMap|LightMap|Matcap|Stock(?:ings?|Range)|Ramp|_ILM",
    r"^(?:_DisTex|_NoiseTex|_SkyStar(?:Mask)?Tex)$",
)
MATERIAL_PROPERTIES = (
    "_Color", "_ShadowColor", "_DarkColor", "_ShadowThreshold", "_ShadowFeather",
    "_EyeShadowColor", "_ExCheekColor", "_ExShyColor", "_ExEyeColor", "_ExMapThreshold",
    "_AlphaCutoff", "_AlphaTestThreshold", "_UseMaterialValuesLUT",
    "_Stockcolor", "_StockDarkcolor", "_StockDarkWidth", "_StockRoughness",
    "_Stockpower", "_Stockpower1", "_Stockthickness", "_StockSP",
    "_MatCapColor", "_MatCapStrength", "_MatCapStrengthInShadow",
    "_RimWidth", "_Rimintensity", "_OutlineWidth", "_OutlineColor",
    "_SpecularColor", "_SpecularRoughness", "_SpecularIntensity", "_SpecularShininess",
    *(f"{prop}{i}" for prop in (
        "_SpecularColor", "_SpecularRoughness", "_SpecularIntensity", "_SpecularShininess",
        "_OutlineColor", "_RimColor",
    ) for i in range(8)),
)
