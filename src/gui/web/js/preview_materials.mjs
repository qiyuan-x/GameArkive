import * as THREE from 'three';

// 只处理 Three.js 的通用材质属性。材质类别、透明策略和光照由各自的游戏管线决定。
export function isHelperMesh(node, pattern) {
  if (pattern.test(node.name)) return true;
  const mats = Array.isArray(node.material) ? node.material : [node.material];
  return mats.length > 0 && mats.every(m => pattern.test(m?.name));
}

export function surfaceOptions(source, props, { aux, blend, lash, hair }) {
  const name = source?.name || '';
  const map = source?.map || null;
  if (map && map.colorSpace !== THREE.SRGBColorSpace) {
    map.colorSpace = THREE.SRGBColorSpace;
    map.needsUpdate = true;
  }

  const cutout = props._AlphaClip === 1;
  const cull = props._Cull ?? props._CullMode;
  const front = cull === 2 || (cull == null && (lash || (hair && blend)));
  return {
    name, map, alphaMap: source?.alphaMap || null,
    color: map ? 0xffffff : (lash ? 0x36222b : source?.color ?? 0xdde2ec),
    side: front ? THREE.FrontSide : cull === 1 ? THREE.BackSide : THREE.DoubleSide,
    transparent: blend,
    depthWrite: !blend,
    opacity: aux ? 0.22 : source?.opacity ?? 1,
    alphaTest: cutout ? (props._Cutoff ?? 0.5) : (blend || lash ? 0.005 : 0),
  };
}

// 保留 Three 的蒙皮、表情、法线、裁剪和色彩空间处理，只替换光照。
export function toonMaterial(options, lightSource, uniforms) {
  const mat = new THREE.MeshToonMaterial(options);
  mat.customProgramCacheKey = () => lightSource;
  mat.onBeforeCompile = shader => {
    Object.assign(shader.uniforms, uniforms);
    shader.fragmentShader = lightSource + shader.fragmentShader.replace(
      '#include <opaque_fragment>',
      `outgoingLight = gameLight(diffuseColor.rgb, normal, -vViewPosition, ${mat.map ? 'vMapUv' : 'vec2(0.0)'});
       #include <opaque_fragment>`,
    );
  };
  return mat;
}

// cache 仅属于一次模型加载。下载、等待整批提交及已绑定槽都可能持有同一张图。
export function queueAtlas(pending, cache, slot, id, load, bind) {
  let entry = cache.get(id);
  if (!entry) {
    entry = { id, users: 0, texture: null };
    cache.set(id, entry);
    entry.ready = load().then(texture => {
      if (cache.get(id) === entry) entry.texture = texture;
      else texture?.dispose();
    }).catch(() => {
      if (cache.get(id) === entry) cache.delete(id);
    });
  }
  slot.request = entry;
  if (slot.bound === entry) return;
  entry.users++;
  pending.push({ slot, entry, bind });
}

function releaseAtlas(cache, entry) {
  if (--entry.users === 0 && cache.get(entry.id) === entry) {
    cache.delete(entry.id);
    entry.texture?.dispose();
  }
}

export async function commitAtlases(pending, cache, current) {
  await Promise.all(pending.map(({ entry }) => entry.ready));
  for (const { slot, entry, bind } of pending) {
    if (!current() || !entry.texture || slot.request !== entry || slot.bound === entry) {
      releaseAtlas(cache, entry);
      continue;
    }
    bind(entry.texture);
    if (slot.bound) releaseAtlas(cache, slot.bound);
    slot.bound = entry;
  }
}

export function collectAtlases(cache, textures) {
  for (const entry of cache.values()) {
    if (entry.texture) textures.add(entry.texture);
  }
  cache.clear();
}

// 分区图保存的是数据。交给浏览器异步解码，不能预乘透明度或改变色域。
export async function loadAtlas(loader, url, flipY) {
  // 内嵌图片只能按 img-src 读取，不能走 fetch。
  if (typeof createImageBitmap !== 'function' || /^(data|blob):/i.test(url)) return loader.loadAsync(url);
  const response = await fetch(url);
  if (!response.ok) throw new Error('贴图加载失败');
  const image = await createImageBitmap(await response.blob(), {
    imageOrientation: flipY ? 'flipY' : 'none',
    premultiplyAlpha: 'none', colorSpaceConversion: 'none',
  });
  const texture = new THREE.Texture(image);
  texture.needsUpdate = true;
  texture.addEventListener('dispose', () => image.close());
  return texture;
}
