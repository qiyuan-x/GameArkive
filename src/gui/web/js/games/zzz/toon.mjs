// ZZZ 风格化渲染。参考 Teyvat0 的 ZZZ_Toon_Maps / Core / Outline 通道约定。
// 使用 Three.js 提供的蒙皮、形态键、深度和输出色彩转换，不依赖 Blender 运行时。

// M.r 的五段从低到高分别对应后缀 5、4、3、2、空。R=1 仍然是第一组。
const partition = `
  uniform vec3 zReady;
  #ifdef HAS_MASK
    uniform sampler2D surfaceData;
    int zoneOf(vec2 uv) {
      // ID 不能插值。边界混色会凭空出现第三种材质，GB 连续通道仍使用常规过滤。
      vec2 size = vec2(textureSize(surfaceData, 0));
      float red = textureLod(surfaceData, (floor(uv * size) + 0.5) / size, 0.0).r;
      return 4 - int(min(floor(red * 5.0), 4.0));
    }
  #endif
`;

const maps = `
  uniform vec3 zShadow[5], zShallow[5], zEmission[5];
  uniform vec4 zSpec[5];
  uniform vec3 zIds;          // 皮肤、两组发丝；5 表示未指定
  uniform vec3 zBaseTint;
  uniform vec3 headOrigin, headUp, headFront;
  uniform float specLevel, zBump, zGloss, zSoftness;
  uniform vec2 zNose;
  #ifdef ZZZ_FRINGE
    uniform vec4 zFringeView;  // 主画面像素大小、相机近远面
    uniform sampler2D zFringeDepth, zEyes;
    uniform float zActor, zFringeOffset;

    float hairCoverage(vec2 screen, float distanceVS) {
      if (any(lessThan(screen, vec2(0.0))) || any(greaterThan(screen, vec2(1.0)))) return 0.0;
      float z = texture2D(zFringeDepth, screen).r;
      float near = zFringeView.z, far = zFringeView.w;
      float gap = distanceVS - near * far / (far - z * (far - near));
      return smoothstep(0.001, 0.012, gap) * (1.0 - smoothstep(0.07, 0.16, gap));
    }

    // 只采样贴近面部的发片。偏移沿主光方向，切换镜头时保持物体空间的宽度。
    float fringeShadow(vec3 key, float distanceVS) {
      vec2 texel = 1.0 / vec2(textureSize(zFringeDepth, 0));
      vec2 screen = gl_FragCoord.xy * zFringeView.xy;
      vec2 shift = key.xy * vec2(texel.x / texel.y, 1.0) * (zFringeOffset / max(distanceVS, 0.1));
      vec2 stepUV = 0.55 * texel;
      vec2 uv = screen + shift;
      return 0.25 * (hairCoverage(uv + stepUV, distanceVS) + hairCoverage(uv - stepUV, distanceVS)
        + hairCoverage(uv + vec2(-stepUV.x, stepUV.y), distanceVS)
        + hairCoverage(uv + vec2(stepUV.x, -stepUV.y), distanceVS));
    }
  #endif
  #ifdef HAS_LIGHT
    uniform sampler2D lightData;
  #endif
  #ifdef HAS_GLOSS
    uniform sampler2D glossData;
  #endif
  #ifdef HAS_MATCAP
    uniform sampler2D zCaps[5];
    uniform vec3 zCapTint[5];
    uniform vec4 zCapSettings[5]; // 强度、混合模式、织物、已加载
    uniform float zUseCapMask;

    // WebGL2 不允许用随像素变化的索引直接读取采样器数组。
    vec3 capTexel(int slot, vec2 uv) {
      if (slot == 0) return textureLod(zCaps[0], uv, 0.0).rgb;
      if (slot == 1) return textureLod(zCaps[1], uv, 0.0).rgb;
      if (slot == 2) return textureLod(zCaps[2], uv, 0.0).rgb;
      if (slot == 3) return textureLod(zCaps[3], uv, 0.0).rgb;
      return textureLod(zCaps[4], uv, 0.0).rgb;
    }
  #endif

  // 用屏幕导数构造切线基，适配 FBX 中没有切线、UV 镜像或退化的网格。
  vec3 detailNormal(vec3 n, vec3 positionVS, vec2 uv, vec2 rg) {
    vec3 a = cross(dFdy(positionVS), n), b = cross(n, dFdx(positionVS));
    vec2 dx = dFdx(uv), dy = dFdy(uv);
    vec3 t = a * dx.x + b * dy.x;
    vec3 v = a * dx.y + b * dy.y;
    float size = max(dot(t, t), dot(v, v));
    if (size < 1e-18) return n;
    vec2 xy = (rg * 2.0 - 1.0) * zBump;
    float z = sqrt(max(0.001, 1.0 - dot(xy, xy)));
    return normalize(n * z + (t * xy.x + v * xy.y) * inversesqrt(size));
  }
`;

const lighting = `
  vec3 tone(vec3 base, int slot, float light, float softness) {
    float mid = smoothstep(-0.49 - softness, -0.32 + softness, light);
    float clear = smoothstep(-softness, softness, light);
    vec3 tint = mix(zShadow[slot], zShallow[slot], mid);
    return base * mix(tint, vec3(1.025, 1.01, 1.0), clear);
  }

  vec3 faceLight(vec4 albedo, vec2 uv, vec3 n, vec3 eye, vec3 key) {
    vec3 base = albedo.rgb * zBaseTint;
    vec3 neck = tone(base, 0, dot(n, key) - 0.09, zSoftness);
    vec3 face = tone(base, 0, dot(n, key) + 0.32, 0.24);
    #ifdef HAS_LIGHT
      if (zReady.x > 0.5 && dot(headFront, headFront) > 0.5) {
        vec3 right = normalize(cross(headUp, headFront));
        vec2 local = vec2(dot(key, right), dot(key, headFront));
        float angle = acos(clamp(local.y / max(length(local), 0.001), -1.0, 1.0)) / 3.141593;
        // 只镜像光照阈值，脸和脖子的分界保持在原始 UV。
        vec4 mask = texture2D(lightData, uv);
        float threshold = local.x < 0.0 ? texture2D(lightData, vec2(1.0 - uv.x, uv.y)).r : mask.r;
        float softness = mix(0.13, 0.025, mask.g);
        face = tone(base, 0, (threshold - angle) * 2.5, softness);
        // 脸部固有色的 A 是鼻尖线条，不是透明度。侧脸或抬头时淡出。
        float front = dot(eye, headFront);
        float limit = mix(zNose.x, zNose.y, max(dot(eye, headUp), 0.0));
        float nose = (1.0 - albedo.a) * smoothstep(limit - 0.12, limit, front);
        face *= 1.0 - nose * 0.26;
        #ifdef ZZZ_FRINGE
          float fringe = fringeShadow(key, 1.0 / gl_FragCoord.w);
          face *= mix(vec3(1.0), vec3(0.80, 0.71, 0.73), fringe * smoothstep(0.08, 0.7, front));
        #endif
        return mix(neck, face, mask.a);
      }
    #endif
    return face;
  }

  float hairBand(vec3 n, vec3 pos, vec3 halfDir, float gloss) {
    vec3 up = vec3(0.0, 1.0, 0.0);
    if (dot(headUp, headUp) > 0.5) {
      up = headUp;
      vec3 radial = normalize(pos - headOrigin);
      n = normalize(n + radial * smoothstep(0.0, 0.94, dot(radial, up)) * 1.65);
    }
    float offset = abs(dot(n - halfDir, up));
    return 1.0 - smoothstep(0.022, mix(0.145, 0.074, gloss), offset);
  }

  #ifdef HAS_MATCAP
    vec3 reflectZone(vec3 color, int slot, vec2 uv, vec3 n, float facing, float capMask, float light) {
      vec4 info = zCapSettings[slot];
      if (info.w < 0.5) return color;
      #ifdef HAS_MASK
        if (zReady.y < 0.5) return color;
      #endif
      bool fabric = info.z > 0.5;
      // 丝袜贴图是沿织物绘制的渐变；用普通环境球坐标会产生随相机移动的硬竖线。
      vec2 coord = fabric ? fract(uv) : n.xy * 0.46 + 0.5;
      vec3 reflected = capTexel(slot, coord) * zCapTint[slot];
      float weight = clamp(info.x * mix(1.0, capMask, zUseCapMask), 0.0, 1.0);
      if (fabric) {
        // 原贴图已有肤色/织物颜色时保留，底色为黑的专用分区从渐变重建明暗。
        float painted = smoothstep(0.001, 0.036, max(max(color.r, color.g), color.b));
        weight *= mix(1.0, 0.14, painted);
        reflected *= mix(0.47, 0.94, smoothstep(-0.45, 0.4, light)) * (0.48 + 0.52 * facing);
      }
      if (info.y < 0.5) return mix(color, reflected, weight);
      if (info.y < 1.5) return color + reflected * weight;
      vec3 overlay = mix(2.0 * color * reflected, 1.0 - 2.0 * (1.0 - color) * (1.0 - reflected), step(vec3(0.5), color));
      return mix(color, max(overlay, vec3(0.0)), weight);
    }
  #endif

  vec3 shadeSurface(vec4 albedo, vec3 n, vec3 pos, vec2 uv) {
    vec3 eye = normalize(-pos);
    vec3 key = normalize(vec3(-0.42, 0.68, 0.60));
    #ifdef ZZZ_FACE
      return faceLight(albedo, uv, n, eye, key);
    #else
      int slot = 0;
      vec2 surface = vec2(0.0, 1.0);
      #ifdef HAS_MASK
        if (zReady.y > 0.5) {
          slot = zoneOf(uv);
          surface = texture2D(surfaceData, uv).gb;
        }
      #endif
      float bias = 0.0;
      #ifdef HAS_LIGHT
        if (zReady.x > 0.5) {
          vec3 detail = texture2D(lightData, uv).rgb;
          n = detailNormal(n, pos, uv, detail.rg);
          bias = clamp((detail.b - 0.5) * 4.0, -1.0, 1.0);
        }
      #endif
      vec2 finish = vec2(0.5, 0.0);
      #ifdef HAS_GLOSS
        if (zReady.z > 0.5) finish = texture2D(glossData, uv).gb;
      #endif
      float gloss = clamp(finish.x * zGloss, 0.0, 1.0);
      float metal = surface.x;
      float facing = clamp(dot(n, eye), 0.0, 1.0);
      bool skin = float(slot) == zIds.x;
      bool hair = false;
      #ifdef ZZZ_HAIR
        hair = true;
      #elif defined(HAS_MASK) && !defined(ZZZ_ACCESSORY)
        hair = zReady.y > 0.5 && (float(slot) == zIds.y || float(slot) == zIds.z);
      #endif
      float nl = dot(n, key) - 0.09 + bias;
      if (!gl_FrontFacing && !skin && !hair) nl -= 0.22;
      vec3 base = albedo.rgb * zBaseTint;
      vec3 color = tone(base, slot, nl, skin ? max(zSoftness, 0.09) : zSoftness);
      vec3 halfDir = normalize(eye + key);
      vec4 spec = zSpec[slot];
      float lobe = smoothstep(0.88 + 0.06 * gloss + 0.035 * metal, 0.99, dot(n, halfDir));
      float shine = surface.y * lobe * (specLevel + 0.55 * metal);
      if (hair) {
        float band = hairBand(n, pos, halfDir, gloss);
        shine = specLevel * (0.78 * band + smoothstep(0.01, 0.52, surface.y) * 1.55);
      }
      color += (base + 0.18) * spec.rgb * spec.w * shine * smoothstep(-0.1, 0.6, nl);
      #ifdef HAS_MATCAP
        color = reflectZone(color, slot, uv, n, facing, finish.y, nl);
      #endif
      float rim = (1.0 - smoothstep(0.055, 0.32, facing)) * smoothstep(-0.18, 0.68, n.y - n.x * 0.5);
      color += (base + 0.16) * rim * vec3(0.11, 0.15, 0.22);
      #if defined(ZZZ_FRINGE) && defined(ZZZ_HAIR)
        // 只混合同一人物的眼睛，限制在额前；侧脸、背面和后发不显示透眼。
        vec4 eyes = texture2D(zEyes, gl_FragCoord.xy * zFringeView.xy);
        if (abs(eyes.a - zActor) < 0.001) {
          float front = smoothstep(0.45, 0.98, dot(headFront, eye));
          float bangs = smoothstep(0.015, 0.075, dot(headFront, pos - headOrigin));
          color = mix(color, min(eyes.rgb, color), 0.38 * front * bangs);
        }
      #endif
      return color + zEmission[slot] * base * smoothstep(0.25, 1.0, finish.y);
    #endif
  }
`;

export const toonFragment = partition + maps + lighting;

export const outlineFragment = partition + `
  uniform vec3 zOutline[5];
  vec3 outlineColor(vec3 base, vec3 n, vec2 uv) {
    int slot = 0;
    #ifdef HAS_MASK
      if (zReady.y > 0.5) slot = zoneOf(uv);
    #endif
    float lit = smoothstep(-0.4, 0.65, dot(-n, normalize(vec3(-0.42, 0.68, 0.60))));
    return (base + 0.035) * zOutline[slot] * mix(0.10, 0.24, lit);
  }
`;
