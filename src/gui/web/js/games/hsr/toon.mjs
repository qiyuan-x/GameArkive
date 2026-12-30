// ID 取原分辨率像素中心；照明和织物仍使用连续过滤。PNG 已经上下翻转，纹理坐标从底行起。
const zones = `
  uniform sampler2D hLight;
  uniform bool hLightReady;
  int hsrZone(vec2 uv) {
    #ifdef HSR_HAIR
      return 0;
    #else
      if (!hLightReady) return 0;
      vec2 size = vec2(textureSize(hLight, 0));
      float id = textureLod(hLight, (floor(uv * size) + 0.5) / size, 0.0).a;
      return min(7, int(floor(id * 8.0)));
    #endif
  }
`;

export const outlineFragment = zones + 'uniform vec3 hOutline[8];\n';

export const toonFragment = zones + `
  uniform vec3 hKey, hUp, hFront, hOrigin, hBase, hDark;
  uniform vec3 hSpec[8], hFinish[8], hRim[8];
  uniform vec2 hEdge;
  uniform float hMetal;

  #ifdef HSR_FACE
    uniform sampler2D hFace, hExpression;
    uniform bool hFaceReady, hExpressionReady;
    uniform vec3 hFaceParams, hCheek, hShy, hEye;

    vec3 faceLight(vec3 base, vec3 n, vec2 uv) {
      float lit = smoothstep(-0.65, 0.12, dot(n, hKey));
      if (hFaceReady) {
        vec3 right = normalize(cross(hUp, hFront));
        vec2 dir = vec2(dot(hKey, right), dot(hKey, hFront));
        float angle = acos(clamp(dir.y / max(length(dir), 0.001), -1.0, 1.0)) / 3.141593;
        vec2 coord = vec2(dir.x < 0.0 ? 1.0 - uv.x : uv.x, uv.y);
        float sdf = texture2D(hFace, coord).a;
        float feather = clamp(hFaceParams.y, 0.012, 0.15);
        lit = smoothstep(-feather, feather, sdf - angle + hFaceParams.x);
      }
      if (hExpressionReady) {
        vec3 e = texture2D(hExpression, uv).rgb;
        base *= mix(vec3(1.0), hCheek, e.r * 0.32);
        base *= mix(vec3(1.0), hShy, e.g * 0.24);
        base *= mix(vec3(1.0), hEye, smoothstep(min(0.99, hFaceParams.z), 1.0, e.b) * 0.18);
      }
      return base * mix(hDark, vec3(1.0), lit);
    }
  #else
    uniform sampler2D hWarm, hCool, hStock, hCap, hMask, hNormal;
    uniform bool hWarmReady, hCoolReady, hStockReady, hCapReady, hMaskReady, hNormalReady;
    uniform vec3 hFabric, hFabricDark, hCapTint;
    uniform vec4 hStockST, hWeave;
    uniform vec2 hPower, hCapStrength;

    vec3 fabric(vec3 base, float facing, vec2 uv) {
      vec2 mask = texture2D(hStock, uv).rg;
      float detail = texture2D(hStock, uv * hStockST.xy + hStockST.zw).b;
      float edge = pow(1.0 - facing, max(0.15, hPower.x));
      float shine = pow(facing, max(1.0, hPower.y)) * (1.0 - hWeave.z);
      vec3 tint = mix(hFabric, hFabricDark, smoothstep(0.0, max(0.1, hWeave.y), edge) * 0.55);
      vec3 cloth = mix(base, base * tint, clamp(hWeave.x + edge * 0.35 - mask.g * 0.5, 0.0, 1.0));
      cloth = cloth * (0.89 + detail * 0.16) + tint * shine * hWeave.w * 0.26;
      return mix(base, cloth, mask.r);
    }

    vec3 mappedNormal(vec3 n, vec3 pos, vec2 uv) {
      vec3 p = cross(dFdy(pos), n), q = cross(n, dFdx(pos));
      vec3 t = p * dFdx(uv).x + q * dFdy(uv).x;
      vec3 b = p * dFdx(uv).y + q * dFdy(uv).y;
      float scale = max(dot(t,t), dot(b,b));
      if (scale < 1e-18) return n;
      vec3 m = texture2D(hNormal, uv).xyz * 2.0 - 1.0;
      return normalize(n * max(0.2, m.z) + (t * m.x + b * m.y) * inversesqrt(scale));
    }

    vec3 ramp(int id, float shade, float sun) {
      vec2 coord = vec2(mix(0.08, 0.99, shade), (float(id) + 0.5) / 8.0);
      vec3 fallback = mix(hDark, vec3(1.0), shade);
      if (!hLightReady) return fallback;
      vec3 warm = hWarmReady ? texture2D(hWarm, coord).rgb : fallback;
      vec3 cool = hCoolReady ? texture2D(hCool, coord).rgb : warm;
      return hWarmReady ? mix(cool, warm, sun) : cool;
    }
  #endif

  vec3 hsrLight(vec4 albedo, vec3 n, vec3 pos, vec2 uv) {
    vec3 base = albedo.rgb * hBase;
    #ifdef HSR_FACE
      return faceLight(base, n, uv);
    #else
      #ifdef HSR_MIRROR
        n = -n;
      #endif
      vec3 view = normalize(-pos);
      if (hNormalReady) n = mappedNormal(n, pos, uv);
      float facing = clamp(dot(n, view), 0.0, 1.0);
      if (hStockReady) base = fabric(base, facing, uv);
      int id = hsrZone(uv);
      vec3 lm = hLightReady ? texture2D(hLight, uv).rgb : vec3(1.0, 0.4, 0.0);
      float nl = dot(n, hKey);
      float diffuse = nl + clamp((lm.g - 0.39) * 2.2, -0.96, 0.9);
      float lit = smoothstep(-0.12, 0.12, diffuse);
      float shade = mix(clamp(diffuse * 0.45 + 0.54, 0.0, 0.7), 1.0, lit);
      vec3 tint = ramp(id, shade, clamp(0.46 + 0.28 * nl, 0.12, 0.85));
      vec3 color = base * tint;
      vec3 halfDir = normalize(view + hKey);
      vec3 finish = hFinish[id];
      float smoothness = clamp(finish.y, 0.015, 0.48);
      float lobe = pow(max(dot(n, halfDir), 0.0), max(1.0, finish.x));
      float spec = smoothstep(1.0 - smoothness, 1.0 + smoothness, lobe + lm.b) * lm.b;
      #ifdef HSR_HAIR
        vec3 crown = normalize(n + 0.52 * normalize(pos - hOrigin));
        float band = 1.0 - smoothstep(0.025, 0.15, abs(dot(crown - halfDir, hUp)));
        spec += (band * 0.24 + lm.b * 0.5) * smoothstep(-0.1, 0.6, nl);
      #endif
      color += (base + 0.22) * hSpec[id] * min(3.0, finish.z) * spec * mix(0.42, 1.0, lit);
      if (hCapReady) {
        float mask = hMaskReady ? texture2D(hMask, uv).r : max(lm.b, hMetal * 0.55);
        vec3 cap = texture2D(hCap, n.xy * 0.48 + 0.5).rgb * hCapTint;
        color += cap * mask * hCapStrength.x * mix(hCapStrength.y, 1.0, lit) * 0.22;
      }
      float edge = 1.0 - smoothstep(0.03, clamp(hEdge.x * 0.18, 0.1, 0.45), facing);
      return color + hRim[id] * (base + 0.12) * edge * lm.r * smoothstep(-0.1, 0.72, nl) * min(hEdge.y, 3.0) * 0.18;
    #endif
  }
`;
