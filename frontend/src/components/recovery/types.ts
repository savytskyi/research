export type BackupKind = 'configuration' | 'full'
export type JobKind = BackupKind | 'verify' | 'restore' | 'adopt'

export type Validation = { ok: boolean; problems: string[]; databases: Record<string, string>; plugins_to_enable: string[] }

export type Job = {
  id: string
  kind: JobKind
  origin?: 'manual' | 'schedule'
  status: 'running' | 'ok' | 'failed'
  started_at: string
  finished_at?: string
  seconds?: number
  error?: string
  progress?: { stage?: string; files?: number; copied_bytes?: number }
  result?: { path?: string; bytes?: number; copied_bytes?: number; validation?: Validation; next_step?: string; replaced_files?: string | null }
}

export type Backup = {
  kind: BackupKind | 'databases'
  path: string
  name: string
  created_at: string | null
  credentials?: 'encrypted' | 'excluded'
  problem: string | null
  verified_at?: string | null
}

export type RecoveryStatus = {
  destination: { path: string; available: boolean; same_disk: string[] }
  recovery_passphrase: boolean
  schedule: Record<string, string>
  last: Record<BackupKind, { success: Job | null; failure: Job | null }>
  history: Job[]
  backups: Backup[]
  job: Job | null
  settings_error: string | null
  hold: { since: string; reason: string } | null
}

export type InventoryReport = {
  locations: Record<string, { path: string; available: boolean; free_bytes: number | null; system_disk: boolean }>
  databases: { name: string; bytes: number | null; path: string; system_disk: boolean; exists: boolean }[]
  components: { id: string; name: string; owner: string; kind: string; loss: string; backup: string; paths: string[]; bytes: number | null; files: number | null }[]
  plugins: { id: string; name: string; version: string | null; enabled: boolean; bytes: number; data_path: string | null; package_retained: boolean; previous_generations: number; recovery: string }[]
}

export type Overview = { status: RecoveryStatus; inventory: InventoryReport }

export type RestorePlan = {
  kind: BackupKind
  created_at: string
  app_version: string
  this_version: string
  platform: string
  credentials: 'encrypted' | 'excluded'
  settings: { kind: string; item: string; action: string }[]
  problems: string[]
  conflicts: string[]
  notes: string[]
  locations?: Record<string, string>
  original_locations?: Record<string, string>
  components?: Record<string, { files: number; bytes: number }>
  plugins?: { id: string; name: string; version: string | null; was_enabled: boolean; problems: string[] }[]
  space?: { path: string; needed_bytes: number; free_bytes: number }[]
}

export type AdoptPlan = {
  selected: Record<string, string>
  databases: Record<string, { status: string }>
  plugins: { id: string; version: string | null; was_enabled: boolean; problems: string[] }[]
  problems: string[]
  conflicts: string[]
  notes: string[]
}
