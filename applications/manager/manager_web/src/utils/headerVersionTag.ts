/** 列表/详情左上角版本标签：有草稿时优先展示草稿，否则展示调用方给出的回退版本。 */
export function resolveHeaderVersionTag(
  draftDirty: boolean,
  fallbackVersion: string | null | undefined,
): { kind: 'draft' } | { kind: 'version'; version: string } | null {
  if (draftDirty) return { kind: 'draft' };
  const version = (fallbackVersion || '').trim();
  return version ? { kind: 'version', version } : null;
}
