export type TemplateVersion = {
  version: string;
  published_at: string;
  published_by: string;
  change_summary: string;
  payload: Record<string, unknown>;
  resolved_payload?: Record<string, unknown> | null;
};

export type TemplateVersionHead = {
  published_version: string | null;
  draft_dirty: boolean;
  draft_updated_at: string | null;
  versions: TemplateVersion[];
};
