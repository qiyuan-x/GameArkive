export const icons = {
  agents: '<circle cx="12" cy="7.8" r="3.6"/><path d="M5.5 20c.4-3.7 3-5.8 6.5-5.8s6.1 2.1 6.5 5.8"/><path d="M18.2 5.2v3M16.7 6.7h3"/>',
  bangboos: '<rect x="6" y="8.5" width="12" height="10.5" rx="4.5"/><path d="M9.5 8.5 8 4.2M14.5 8.5 16 4.2"/><circle cx="10" cy="13.5" r="1"/><circle cx="14" cy="13.5" r="1"/>',
  wengines: '<circle cx="12" cy="12" r="7.5"/><circle cx="12" cy="12" r="2.8"/><path d="M7.5 6.8 9.2 9.4M16.5 6.8 14.8 9.4M12 19.5v-3"/>',
  drives: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.8"/><path d="M12 6.5a5.5 5.5 0 0 0-5.5 5.5M12 17.5a5.5 5.5 0 0 0 5.5-5.5"/>',
  enemies: '<path d="M6.5 6 9 9.5h6L17.5 6l1 7.5-6.5 6.5-6.5-6.5Z"/><path d="M9.5 13h.01M14.5 13h.01"/>',
  protagonists: '<circle cx="9" cy="8.5" r="3"/><path d="M4 19.5c0-2.8 2.2-4.6 5-4.6s5 1.8 5 4.6"/><circle cx="16.5" cy="9" r="2.6"/><path d="M15.5 14.8c2.2.3 4.5 1.7 4.5 4.7"/>',
  npcs: '<circle cx="9" cy="8.5" r="3.2"/><path d="M3.5 19.5c0-3 2.4-4.8 5.5-4.8s5.5 1.8 5.5 4.8"/><circle cx="16.5" cy="9.5" r="2.5"/><path d="M16.5 14.5c2 0 4 1.2 4 4"/>',
  props: '<path d="M12 3 20 7.5v9L12 21 4 16.5v-9Z"/><path d="M4 7.5 12 12l8-4.5M12 12v9"/>',
  images: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><circle cx="9" cy="9.5" r="1.5"/><path d="m5.5 17.5 4.5-4.5 3 3 2.5-2.5 3 4"/>',
};

function actionTailOf(name) {
  const low = (name || '').toLowerCase();
  const idx = low.indexOf('_ani_');
  return idx >= 0 ? low.slice(idx + 5) : low;
}

export function variantActions({ shared, own }) {
  // 独立躯干动作和已合成的外观动作优先于同名通用动作。
  const sharedTails = new Set(shared.map(a => actionTailOf(a.name)));
  const merged = new Set(own.filter(a => a.has_body || a.has_base_clip).map(a => actionTailOf(a.name)));
  return [
    ...shared.filter(a => !merged.has(actionTailOf(a.name))),
    ...own.filter(a => a.has_body || a.has_base_clip || !sharedTails.has(actionTailOf(a.name))),
  ];
}

export function skinOverlay(mainAction, model, entity) {
  if (!mainAction || !model || (model.static_only ?? model.is_weapon) || !entity) return null;
  const key = model.variant_key;
  if (!key || key === model.motion_base || mainAction.variant_key === key) return null;
  const tail = actionTailOf(mainAction.name);
  return entity.actions.find(a => a.variant_key === key && !a.has_body && !a.has_base_clip && actionTailOf(a.name) === tail) || null;
}

export function altIdle(visible, actions) {
  if (visible.length === 1 && visible[0].id === 'col:alt') {
    return actions.find(a => actionTailOf(a.name) === 'p2_maincity_stand_idle_loop');
  }
}

export function needsExpressions(action) {
  return /^(?:p[12]_)?ui_/.test(actionTailOf(action.name));
}

export function showcase(entity, model) {
  if (entity?.section !== 'agents') return null;
  const sc = entity?.showcase;
  if (!sc?.tabs?.length || !sc?.by_variant || !model || (model.static_only ?? model.is_weapon)) {
    return null;
  }
  const byVar = sc.by_variant;
  const vk = model.variant_key || '';
  const base = model.motion_base || '';
  const entry = byVar[vk] || byVar[base];
  if (!entry?.poses) return null;
  const tabs = sc.tabs.filter(t => entry.states[entry.poses[t.id]]);
  if (tabs.length < 2) return null;
  const initialTab = tabs.find(t => t.id === 'detail')?.id || tabs[0].id;
  return { ...entry, tabs, initialTab, label: '代理人界面', transition };
}

function transition(toTab, prevPose, actions, prevTab) {
  const findAct = id => (id ? actions?.find(a => a.id === id) || null : null);
  const targetPose = this.poses[toTab];
  const loopAction = findAct(this.states[targetPose]);
  if (toTab === 'select') {
    return { transAction: findAct(this.states.entry), loopAction, targetPose, fromTab: 'select' };
  }

  // 镜头2和4是固定路线，不根据上一次点击猜测目标，也不轮换两个技能。
  const from = toTab === 'skill1' ? 'detail' : toTab === 'skill2' ? 'equip' : prevPose;
  const transitionId = from && from !== targetPose ? this.transitions[`${from}->${targetPose}`] : null;
  return {
    transAction: findAct(transitionId), loopAction, targetPose,
    fromTab: from === prevPose ? prevTab : from,
  };
}
