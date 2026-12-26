// recovery/api.py payloads (docs/data-recovery.md).
export type RecoveryStatus = 'download_failed' | 'pending_download' | 'pending_upload' | 'processing' | 'validation_failed' | 'processing_failed' | 'completed'
export type RecoveryStage = 'discovery' | 'download' | 'validation' | 'parsing' | 'publication'

export type RecoveryTask = {
  id: number
  source: string
  source_name: string
  report: string
  report_name: string
  period: string
  origin: 'collector' | 'source_status' | 'manual'
  upload_supported: number
  official_url: string | null
  download_url: string | null
  status: RecoveryStatus
  stage: RecoveryStage | null
  reason: string | null
  detail: string | null
  http_status: number | null
  attempts: number
  created_at: string
  updated_at: string
  first_failed_at: string | null
  last_attempted_at: string | null
  link_opened_at: string | null
  retry_requested_at: string | null
  resolved_at: string | null
  resolution: 'automatic' | 'manual_upload' | null
  reopened: number
  note: string | null
  file_types: string[]
  adapter_note: string | null
  scheduler_source: string
  manual_only?: boolean
  uploads?: number
}

export type RecoveryEvent = {
  id: number
  at: string
  kind: string
  stage: string | null
  reason: string | null
  message: string | null
  data: Record<string, unknown> | null
}

export type RecoveryUpload = {
  id: number
  filename: string
  size: number
  sha256: string
  file_type: string | null
  stored_path: string | null
  allow_revision: number
  status: 'rejected' | 'queued' | 'processing' | 'completed' | 'failed'
  stage: string | null
  reason: string | null
  error: string | null
  warnings: string[] | null
  result: Record<string, unknown> | null
  uploaded_at: string
  started_at: string | null
  finished_at: string | null
}

export type RecoverySummary = {
  outstanding: number
  actions: number
  processing: number
  blocked_sources: string[]
  recently_recovered: Array<Pick<RecoveryTask, 'id' | 'source_name' | 'report_name' | 'period' | 'resolution' | 'resolved_at'>>
}

export type RecoveryList = {
  generated_at: string
  summary: RecoverySummary
  tasks: RecoveryTask[]
  reasons: Record<string, string>
  max_upload_bytes: number
}

export type RecoveryTaskDetail = RecoveryTask & { events: RecoveryEvent[]; upload_history: RecoveryUpload[]; max_upload_bytes: number }

export type RecoverySources = {
  reports: Array<{ source: string; report: string; source_name: string; name: string; period_kind: string; file_types: string[]; official_url: string | null }>
  tracking: Array<{ source: string; source_name: string; name: string; official_url: string | null; file_types: string[]; adapter_note: string }>
  reasons: Record<string, string>
  max_upload_bytes: number
}
