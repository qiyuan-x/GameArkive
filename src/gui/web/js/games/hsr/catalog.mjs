import { openCone, closeCone, handleKey } from './lightcones.js';

export const icons = {
  characters: '<circle cx="12" cy="8" r="3.8"/><path d="M5 20c0-3.8 3.1-6 7-6s7 2.2 7 6"/><path d="m18.5 4.2.7 1.5 1.5.7-1.5.7-.7 1.5-.7-1.5-1.5-.7 1.5-.7Z"/>',
  lightcones: '<rect x="5.5" y="3.5" width="13" height="17" rx="2"/><path d="m12 7 1.4 3.1 3.1 1.4-3.1 1.4L12 16l-1.4-3.1L7.5 11.5l3.1-1.4Z"/>',
  relics: '<path d="M12 3.5 18.5 10 12 20.5 5.5 10Z"/><path d="M5.5 10h13M12 3.5V20.5"/>',
  enemies: '<path d="M12 3.5 5 7.2v4.8c0 4.4 2.9 7.3 7 8.8 4.1-1.5 7-4.4 7-8.8V7.2Z"/><path d="M9 11l3 2.5L15 11"/>',
  npcs: '<circle cx="9" cy="8.5" r="3.2"/><path d="M3.5 19.5c0-3 2.4-4.8 5.5-4.8s5.5 1.8 5.5 4.8"/><circle cx="16.5" cy="9.5" r="2.5"/><path d="M16.5 14.5c2 0 4 1.2 4 4"/>',
  images: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><circle cx="9" cy="9.5" r="1.5"/><path d="m5.5 17.5 4.5-4.5 3 3 2.5-2.5 3 4"/>',
};

// 只对有明确不透明着色器绑定的底色展示 RGB。共用贴图含透明材质时保留原样。
export function panelTextures({ textures, materials }) {
  const bindings = Object.values(materials || {});
  return textures.map(tex => {
    if (!tex.is_diffuse && tex.category !== 'basecolor') return tex;
    const uses = bindings.filter(m => [m._MainTex, m._BaseMap, m._AlbedoMap].includes(tex.name));
    const rgb = uses.length && uses.every(m => /\/(CharacterBase|CharacterFace|CharacterHair)$/.test(m.shader)
      && m._AlphaClip !== 1 && m._Surface !== 1 && m._UseAlpha !== 1
      && (m._SrcBlend == null || m._DstBlend == null || (m._SrcBlend === 1 && m._DstBlend === 0)));
    return rgb ? { ...tex, previewRgb: true } : tex;
  });
}

export function variantActions({ shared, own, model }) {
  // 先隔离骨架，再决定无独立动作的外观能否沿用基础动作。
  const sameRig = a => (a.motion_base || '') === (model.motion_base || '');
  own = own.filter(sameRig);
  shared = shared.filter(sameRig);
  if (!own.length) return shared;
  const fallback = model.variant_key && shared.find(a => a.id === model.idle_action_id);
  return fallback ? [fallback, ...own] : own;
}

export function showcase(entity, model) {
  if (entity?.section !== 'characters' || !model || model.static_only || model.is_weapon) return null;
  const rig = model.motion_base || '';
  const key = (rig ? rig + ':' : '') + (model.variant_key || '');
  const sc = entity.showcase;
  const states = sc?.by_variant?.[key]?.states;
  if (!states) return null;
  const actions = new Set(entity.actions.filter(a => (a.motion_base || '') === rig).map(a => a.id));
  const tabs = sc.tabs.filter(t => actions.has(states[t.id]));
  if (tabs.length < 2) return null;
  return { mode: 'motion', label: '角色展示', states, tabs, initialTab: tabs[0].id };
}

export const media = {
  lightcones: { layout: 'cone-grid', open: openCone, close: closeCone, handleKey },
};
