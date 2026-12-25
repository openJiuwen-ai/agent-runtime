import { useEffect, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Modal, ModalCancelButton } from '../../components/Modal';
import { LimitedTextInput } from '../../components/LimitedTextInput';
import { useFormDirty } from '../../hooks/useFormDirty';
import { ExpertPackageTemplateApi, PackageCatalogApi, ApiError } from '../../services/api';
import { toast } from '../../stores/uiStore';
import type { ExpertPackageKind, ExpertPackageTemplate, PackageCatalogItem } from '../../types';

interface Props {
  open: boolean;
  template: ExpertPackageTemplate | null;
  copyFrom?: ExpertPackageTemplate;
  onClose: () => void;
  onSaved: (saved: ExpertPackageTemplate) => void;
  /** 409 冲突：关弹窗并刷新列表，语义与 onSaved 分离。 */
  onConflict: () => void;
}

interface Selection {
  kind: ExpertPackageKind;
  id: string;
  displayName: string;
  version: string;
}

function FieldLabel({ children, required }: { children: ReactNode; required?: boolean }) {
  return (
    <label className="label">
      {children}
      {required && <span className="text-danger ml-0.5" aria-hidden="true">*</span>}
    </label>
  );
}

function itemKey(item: { kind: string; id: string }) {
  return `${item.kind}:${item.id}`;
}

function selectionLabel(item: Selection, catalog: PackageCatalogItem[]) {
  const found = catalog.find((row) => row.kind === item.kind && row.id === item.id);
  return found?.display_name || item.displayName || item.id;
}

export function ExpertPackageTemplateModal({ open, template, copyFrom, onClose, onSaved, onConflict }: Props) {
  const { t } = useTranslation();
  const { markClean, isDirty } = useFormDirty(open);
  const editing = template !== null;
  const [catalog, setCatalog] = useState<PackageCatalogItem[]>([]);
  const [catalogError, setCatalogError] = useState('');
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [searchByKind, setSearchByKind] = useState<Record<ExpertPackageKind, string>>({
    agent_template: '',
    agent_group: '',
  });
  const [selected, setSelected] = useState<Selection[]>([]);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    const sourceTemplate = template ?? copyFrom;
    const nextName = sourceTemplate
      ? !template && copyFrom ? `${sourceTemplate.template_name.slice(0, 117)} - copy` : sourceTemplate.template_name
      : '';
    const nextSelected = (sourceTemplate?.packages ?? []).map((item) => ({
      kind: item.kind,
      id: item.asset_id,
      displayName: '',
      version: item.version || '',
    }));
    setName(nextName);
    setDescription(sourceTemplate?.description || '');
    setSelected(nextSelected);
    setSearchByKind({ agent_template: '', agent_group: '' });
    markClean({
      name: nextName,
      description: sourceTemplate?.description || '',
      selected: nextSelected.map(item => `${item.kind}:${item.id}:${item.version}`).sort(),
    });
    setCatalog([]);
    setCatalogLoading(true);
    setCatalogError('');
    PackageCatalogApi.catalog()
      .then((page) => {
        const items = page.items ?? [];
        setCatalog(items);
        setCatalogError(page.error || '');
        setSelected((current) => current.map((item) => {
          const found = items.find((row) => row.kind === item.kind && row.id === item.id);
          if (!found) return { ...item, displayName: item.displayName || item.id };
          return {
            ...item,
            displayName: found.display_name || item.id,
            version: item.version || found.version || '',
          };
        }));
      })
      .catch((error: unknown) => {
        setCatalog([]);
        setCatalogError(error instanceof ApiError ? error.detail : (error as Error).message);
      })
      .finally(() => setCatalogLoading(false));
  }, [open, template, copyFrom, markClean]);

  const toggle = (item: PackageCatalogItem) => {
    const key = itemKey(item);
    setSelected((current) => {
      if (current.some((row) => itemKey(row) === key)) {
        return current.filter((row) => itemKey(row) !== key);
      }
      return [
        ...current,
        {
          kind: item.kind,
          id: item.id,
          displayName: item.display_name || item.id,
          version: item.version || '',
        },
      ];
    });
  };

  const save = async () => {
    const templateName = name.trim();
    if (!templateName) {
      toast('danger', t('expertPackageTemplate.fieldRequired', { field: t('expertPackageTemplate.templateName') }));
      return;
    }
    if (selected.length === 0) {
      toast('danger', t('expertPackageTemplate.pickRequired'));
      return;
    }
    const packages = selected.map((item) => ({
      kind: item.kind,
      asset_id: item.id,
      version: item.version.slice(0, 64),
    }));
    setSaving(true);
    try {
      let saved: ExpertPackageTemplate;
      if (editing && template) {
        saved = await ExpertPackageTemplateApi.update(template.template_id, {
          template_name: templateName,
          description: description.trim(),
          packages,
          expected_revision: template.revision ?? 0,
        });
      } else {
        saved = await ExpertPackageTemplateApi.create({
          template_name: templateName,
          description: description.trim(),
          packages,
          enabled: true,
        });
      }
      toast('success', t('success.saved'));
      onSaved(saved);
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        toast('danger', t('expertPackageTemplate.conflictStale'));
        onConflict();
        return;
      }
      toast('danger', t('errors.saveFailed', {
        detail: error instanceof ApiError ? error.detail : (error as Error).message,
      }));
    } finally {
      setSaving(false);
    }
  };

  const column = (title: string, kind: ExpertPackageKind) => {
    const catalogItems = catalog.filter((item) => item.kind === kind);
    const savedOnly = selected.filter(
      (item) => item.kind === kind && !catalogItems.some((row) => row.id === item.id),
    );
    const empty = !catalogLoading && catalogItems.length === 0 && savedOnly.length === 0;
    const query = searchByKind[kind];
    const keyword = query.trim().toLowerCase();
    const filteredCatalogItems = keyword
      ? catalogItems.filter((item) => (
        (item.display_name || '').toLowerCase().includes(keyword)
        || item.id.toLowerCase().includes(keyword)
      ))
      : catalogItems;
    const filteredSavedOnly = keyword
      ? savedOnly.filter((item) => (
        item.displayName.toLowerCase().includes(keyword)
        || item.id.toLowerCase().includes(keyword)
      ))
      : savedOnly;
    const noMatch = !catalogLoading && !empty && filteredCatalogItems.length === 0 && filteredSavedOnly.length === 0;
    const searchPlaceholder = t('expertPackageTemplate.searchCatalogPlaceholder', { kind: title });
    return (
      <div className="min-w-0 flex-1">
        <div className="mb-2 flex items-center justify-between gap-2">
          <div className="shrink-0 text-sm font-medium">{title}</div>
          <input
            type="search"
            className="input min-w-0 flex-1 max-w-[15rem] !py-1 text-sm"
            aria-label={searchPlaceholder}
            placeholder={searchPlaceholder}
            value={query}
            onChange={(e) => setSearchByKind((prev) => ({ ...prev, [kind]: e.target.value }))}
          />
        </div>
        {catalogLoading ? (
          <div className="text-sm text-muted">{t('common.loading')}</div>
        ) : empty ? (
          <div className="text-sm text-muted">{t('expertPackageTemplate.catalogEmpty')}</div>
        ) : noMatch ? (
          <div className="text-sm text-muted">{t('expertPackageTemplate.catalogNoMatch', { kind: title })}</div>
        ) : (
          <div className="flex max-h-64 flex-col gap-1 overflow-auto">
            {filteredCatalogItems.map((item) => {
              const active = selected.some((row) => itemKey(row) === itemKey(item));
              return (
                <button
                  key={itemKey(item)}
                  type="button"
                  aria-pressed={active}
                  className={`rounded border px-2 py-1.5 text-left text-sm ${active ? 'border-[var(--primary)] bg-[var(--accent-subtle)]' : 'border-border'}`}
                  onClick={() => toggle(item)}
                >
                  <div className="font-medium">{active ? '✓ ' : ''}{item.display_name || item.id}</div>
                  <div className="mono text-[11px] text-muted break-all">{item.id}</div>
                </button>
              );
            })}
            {filteredSavedOnly.map((item) => (
              <button
                key={itemKey(item)}
                type="button"
                aria-pressed
                className="rounded border border-[var(--primary)] bg-[var(--accent-subtle)] px-2 py-1.5 text-left text-sm"
                onClick={() => setSelected((current) => current.filter((row) => itemKey(row) !== itemKey(item)))}
              >
                <div className="font-medium">✓ {selectionLabel(item, catalog)}</div>
                <div className="mono text-[11px] text-muted break-all">{item.id}</div>
              </button>
            ))}
          </div>
        )}
      </div>
    );
  };

  return (
    <Modal
      open={open}
      title={editing ? t('expertPackageTemplate.edit') : t('expertPackageTemplate.new')}
      onClose={onClose}
      dirty={isDirty({ name, description, selected: selected.map(item => `${item.kind}:${item.id}:${item.version}`).sort() })}
      size="lg"
      footer={
        <>
          <ModalCancelButton />
          <button className="btn primary" disabled={saving} onClick={() => void save()}>
            {t('common.save')}
          </button>
        </>
      }
    >
      <div className="mb-3">
        <FieldLabel required>{t('expertPackageTemplate.templateName')}</FieldLabel>
        <LimitedTextInput value={name} onChange={setName} maxLength={128} />
      </div>
      <div className="mb-4">
        <FieldLabel>{t('expertPackageTemplate.templateDescription')}</FieldLabel>
        <LimitedTextInput value={description} onChange={setDescription} maxLength={512} />
      </div>
      <div>
        {catalogError && !catalogLoading && catalog.length === 0 ? (
          <div className="mb-2 text-sm text-muted">{t('expertPackageTemplate.catalogEmpty')}</div>
        ) : null}
        <div className="mb-2 text-sm text-muted">
          {t('expertPackageTemplate.selectedCount', { count: selected.length })}
        </div>
        {selected.length > 0 && !catalogLoading ? (
          <div className="mb-3 flex max-h-24 flex-wrap gap-1.5 overflow-auto">
            {selected.map((item) => {
              const label = selectionLabel(item, catalog);
              return (
                <span
                  key={itemKey(item)}
                  className="inline-flex max-w-full items-center gap-1 rounded border border-[var(--primary)] bg-[var(--accent-subtle)] px-2 py-0.5 text-xs"
                >
                  <span className="truncate">{label}</span>
                  <button
                    type="button"
                    className="shrink-0 leading-none text-muted hover:text-inherit"
                    aria-label={`${t('common.delete')} ${label}`}
                    onClick={() => setSelected((current) => current.filter((row) => itemKey(row) !== itemKey(item)))}
                  >
                    ×
                  </button>
                </span>
              );
            })}
          </div>
        ) : null}
        <div className="flex gap-4">
          {column(t('expertPackageTemplate.kind.agent_template'), 'agent_template')}
          {column(t('expertPackageTemplate.kind.agent_group'), 'agent_group')}
        </div>
      </div>
    </Modal>
  );
}
