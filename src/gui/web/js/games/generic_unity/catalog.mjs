export const icons = {
  models: '<path d="M12 3 20 7.5v9L12 21 4 16.5v-9Z"/><path d="M4 7.5 12 12l8-4.5M12 12v9"/>',
  textures: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><circle cx="9" cy="9.5" r="1.5"/><path d="m5.5 17.5 4.5-4.5 3 3 2.5-2.5 3 4"/>',
};

export function variantActions({ shared, own }) {
  return own.length ? own : shared;
}
