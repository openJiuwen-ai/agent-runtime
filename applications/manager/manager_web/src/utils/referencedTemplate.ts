import { ApiError } from '../services/api';

type Translate = (key: string, options?: Record<string, unknown>) => string;

type MissingRef = { slot?: string; template_id?: string };

const REF_NOT_FOUND_CODES = new Set([
  'referenced_template_not_found',
]);

function missingTemplateIds(detail: {
  template_id?: string;
  missing?: MissingRef[];
} | undefined): string[] {
  const fromList = (detail?.missing || [])
    .map((item) => String(item?.template_id || '').trim())
    .filter(Boolean);
  if (fromList.length) return [...new Set(fromList)];
  const single = String(detail?.template_id || '').trim();
  return single ? [single] : [];
}

/** 保存 Agent 模板时引用已删除资源的本地化提示。 */
export function referencedTemplateMessage(
  error: unknown,
  t: Translate,
): string | undefined {
  if (!(error instanceof ApiError)) return undefined;
  const detail = (error.raw as {
    detail?: { code?: string; slot?: string; template_id?: string; missing?: MissingRef[] };
  } | undefined)?.detail;
  const code = detail?.code ?? error.code;
  if (!code || !REF_NOT_FOUND_CODES.has(code)) return undefined;
  const ids = missingTemplateIds(detail);
  const templateId = ids.join(', ');
  if (ids.length > 1) {
    return t('policies.templateRef.missingReferencedMany', { id: templateId });
  }
  const slot = String(detail?.slot || detail?.missing?.[0]?.slot || '');
  const slotName = slot
    ? t(`policies.templateRef.slots.${slot}`, { defaultValue: slot })
    : t('policies.templateRef.title');
  return t('policies.templateRef.missingReferenced', { slot: slotName, id: templateId });
}

export function isReferencedTemplateMissing(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  const detail = (error.raw as { detail?: { code?: string } } | undefined)?.detail;
  const code = detail?.code ?? error.code;
  return !!code && REF_NOT_FOUND_CODES.has(code);
}
