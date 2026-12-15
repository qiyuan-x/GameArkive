import * as THREE from 'three';
import { isHelperMesh, surfaceOptions, toonMaterial } from '../../preview_materials.mjs';

export { drawStage, createFloor } from './stage.mjs';
export const roots = ['Root_M'];
export const stageColor = '#131932';

const HELPER_RE = /hairshadow|eyeshadow|shadowmask|outline|collider|hitbox|(?:^|_)(?:fx|eff)(?:_|$)|(?:^|_)effect$|projection|^(?:mat_)?face_?mask(?:_\d+)?$/i;
const BLEND_RE = /(?:^|_)(?:t|trans|transparent|alpha|glass)(?:_|$)/i;

function partKind(mesh, material) {
  const name = `${mesh} ${material}`;
  if (/eye|iris|pupil|lash|brow/i.test(name)) return 'eye';
  if (/face|mouth|tooth|teeth|blush/i.test(name)) return 'face';
  const hair = /hair|bangs|braid|ponytail/i.test(name);
  if (hair) return 'hair';
  if (/weapon|gun|sword|blade|cannon|floater|wing|shield|metal|armor/i.test(name)) return 'metal';
  return 'body';
}

const GAME_LIGHT = `
  uniform vec3 shadowTint;
  uniform vec4 response; // 阴影分界、过渡宽度、发丝高光、金属高光
  vec3 gameLight(vec3 base, vec3 n, vec3 positionVS, vec2 uv) {
    vec3 viewDir = normalize(-positionVS);
    vec3 key = normalize(vec3(-0.42, 0.68, 0.60));
    float nl = dot(n, key);
    float light = smoothstep(response.x - response.y, response.x + response.y, nl);
    vec3 color = base * mix(shadowTint, vec3(1.03, 1.01, 1.0), light);
    vec3 halfDir = normalize(key + viewDir);
    float shine = smoothstep(0.945, 0.98, dot(n, halfDir)) * response.w;
    float strand = 1.0 - smoothstep(0.02, 0.09, abs(n.y - halfDir.y));
    shine += strand * response.z * smoothstep(0.2, 0.7, nl);
    float edge = 1.0 - smoothstep(0.06, 0.32, abs(dot(n, viewDir)));
    float rim = edge * smoothstep(-0.2, 0.65, n.y - n.x * 0.5);
    return color + (base + 0.18) * (shine + rim * vec3(0.11, 0.15, 0.22));
  }
`;

const RESPONSE = {
  face: [-0.32, 0.28, 0, 0],
  hair: [0.10, 0.07, 0.14, 0.04],
  body: [0.08, 0.07, 0, 0.015],
  metal: [0.16, 0.04, 0, 0.38],
};

export const isHelper = node => isHelperMesh(node, HELPER_RE);

export function createMaterial(source, meshName, helper, materials, gameStyle) {
  const name = source?.name || '';
  const props = materials?.[name] || {};
  const map = source?.map;
  // 星铁眼影与脸共用网格，在贴图与风格化渲染下均显示正片叠底阴影。
  if (!map && /eyeshadow/i.test(name)) {
    const rgba = props._EyeShadowColor;
    const color = new THREE.Color();
    if (rgba) color.lerp(new THREE.Color().fromArray(rgba), rgba[3]);
    return new THREE.MeshBasicMaterial({
      name, visible: Boolean(rgba), color, transparent: true,
      depthWrite: false, blending: THREE.MultiplyBlending, premultipliedAlpha: true,
    });
  }

  const kind = partKind(meshName, name);
  const aux = helper || HELPER_RE.test(name);
  const blend = aux || props._Surface === 1 || props._UseAlpha === 1 ||
    BLEND_RE.test(name) || Boolean(source?.transparent || source?.alphaMap);
  const lash = /lash|brow/i.test(name) || /lash|brow/i.test(meshName);
  const options = surfaceOptions(source, props, { aux, blend, lash, hair: kind === 'hair' });
  if (!gameStyle || kind === 'eye' || aux) return new THREE.MeshBasicMaterial(options);
  const shadow = props._ShadowColor;
  const tint = kind === 'face' ? new THREE.Color(0.87, 0.67, 0.67) : new THREE.Color(0.51, 0.49, 0.62);
  if (shadow?.length >= 3) {
    tint.lerp(new THREE.Color().fromArray(shadow), 0.72);
  }
  return toonMaterial(options, GAME_LIGHT, {
    shadowTint: { value: tint },
    response: { value: new THREE.Vector4(...RESPONSE[kind]) },
  });
}
