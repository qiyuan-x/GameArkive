import * as THREE from 'three';

// 同一相机的一次小型预绘制：深度存发片，颜色存眼部，A 存人物编号。
// 只接独立头发/面部网格，不把共用身体图集或头饰当成刘海。
export function createSurfacePass(items, heads, materialsOf) {
  const rigs = new Map();
  for (const item of items) {
    const head = heads.get(item.ownerRig);
    if (!head) continue;
    const mats = materialsOf(item.node);
    const list = Array.isArray(mats) ? mats : [mats];
    if (!rigs.has(head)) rigs.set(head, { hair: [], face: [], eyes: [] });
    const rig = rigs.get(head);
    for (const mat of list) {
      if (mat?.defines?.ZZZ_HAIR) rig.hair.push(mat);
      if (mat?.defines?.ZZZ_FACE) rig.face.push(mat);
      if (mat?.isAgentEye) rig.eyes.push(mat);
    }
  }
  const pairs = [...rigs.values()].filter(r => r.hair.length && r.face.length);
  if (!pairs.length) return null;

  const pass = new THREE.Scene();
  const target = new THREE.WebGLRenderTarget(1, 1, {
    depthTexture: new THREE.DepthTexture(1, 1),
    minFilter: THREE.NearestFilter, magFilter: THREE.NearestFilter,
  });
  const view = new THREE.Vector4();
  const shift = { value: 0 };
  const size = new THREE.Vector2();
  const clear = new THREE.Color();
  const proxies = new Map();
  const skip = new THREE.MeshBasicMaterial({ visible: false });

  for (const [id, rig] of pairs.entries()) {
    const tag = (id + 1) / 255;
    for (const mat of [...rig.face, ...rig.hair]) {
      mat.defines.ZZZ_FRINGE = 1;
      Object.assign(mat.zoneUniforms, {
        zFringeView: { value: view },
        zFringeOffset: shift,
        zFringeDepth: { value: target.depthTexture },
        zEyes: { value: target.texture },
        zActor: { value: tag },
      });
    }
    for (const hair of rig.hair) {
      // 只让实际可见的发丝投影，裁剪贴图的空白处不写入深度。
      const { side, alphaTest, map, alphaMap, opacity } = hair;
      proxies.set(hair, new THREE.MeshBasicMaterial({
        colorWrite: false, side, alphaTest, opacity,
        map: alphaTest ? map : null, alphaMap: alphaTest ? alphaMap : null,
      }));
    }
    for (const eye of rig.eyes) {
      const copy = eye.clone();
      copy.depthTest = copy.depthWrite = false;
      copy.transparent = false;
      copy.customProgramCacheKey = () => 'zzz:eye-layer';
      copy.onBeforeCompile = shader => {
        eye.onBeforeCompile(shader);
        shader.uniforms.zActor = { value: tag };
        shader.fragmentShader = 'uniform float zActor;\n' + shader.fragmentShader.replace(
          '#include <opaque_fragment>', '#include <opaque_fragment>\n gl_FragColor.a = zActor;',
        );
      };
      proxies.set(eye, copy);
    }
  }

  const meshes = [];
  for (const { node } of items) {
    const mats = materialsOf(node);
    const list = Array.isArray(mats) ? mats : [mats];
    if (!list.some(m => proxies.has(m))) continue;
    const proxy = node.clone(false);
    proxy.material = Array.isArray(mats) ? list.map(m => proxies.get(m) || skip) : proxies.get(mats);
    proxy.morphTargetInfluences = node.morphTargetInfluences;
    proxy.matrixAutoUpdate = false;
    proxy.frustumCulled = false;
    meshes.push({ node, proxy });
    pass.add(proxy);
  }

  return {
    render(renderer, scene, camera) {
      renderer.getDrawingBufferSize(size);
      if (!size.x || !size.y) return;
      shift.value = 0.0033 * camera.projectionMatrix.elements[5];
      const scale = Math.min(1, 1024 / Math.max(size.x, size.y));
      target.setSize(Math.max(1, Math.round(size.x * scale)), Math.max(1, Math.round(size.y * scale)));
      view.set(1 / size.x, 1 / size.y, camera.near, camera.far);
      scene.updateMatrixWorld();
      for (const { node, proxy } of meshes) {
        proxy.visible = node.visible;
        proxy.matrix.copy(node.matrixWorld);
      }
      const previous = renderer.getRenderTarget();
      const alpha = renderer.getClearAlpha();
      renderer.getClearColor(clear);
      try {
        renderer.setRenderTarget(target);
        renderer.setClearColor(0, 0);
        renderer.render(pass, camera);
      } finally {
        renderer.setRenderTarget(previous);
        renderer.setClearColor(clear, alpha);
      }
    },
    dispose() {
      target.dispose();
      for (const mat of new Set(proxies.values())) mat.dispose();
      skip.dispose();
      pass.clear();
    },
  };
}
