export interface Track {
  id: string
  path: string
  rel_path: string
  library_root: string
  file_size: number
  mtime_ns: number
  format: string
  duration_ms: number
  bitrate_kbps: number
  sample_rate_hz: number
  bit_depth: number
  channels: number
  lossless: boolean
  title: string
  artist: string
  album: string
  album_artist: string
  date: string
  year: string
  track_number: string
  track_total: string
  disc_number: string
  disc_total: string
  genre: string
  comment: string
  isrc: string
  musicbrainz_recording_id: string
  has_cover: boolean
  has_embedded_lyrics: boolean
  has_sidecar_lrc: boolean
  scrape_status: string
  last_op_id?: string | null
  updated_at: number
  lyrics?: string
}

export interface FolderNode {
  key: string
  label: string
  count: number
  children: FolderNode[]
}

export interface LibraryStats {
  total: number
  missing_tags: number
  missing_cover: number
  missing_lyrics: number
  review: number
}

export interface ScrapedCandidate {
  provider: string
  source_id: string
  title: string
  artist: string
  artists: string[]
  album: string
  album_artist: string
  date: string
  year: string
  track_number: string
  track_total: string
  disc_number: string
  disc_total: string
  genre: string
  duration_ms: number
  isrc: string
  musicbrainz_recording_id: string
  cover_url: string
  cover_resolution: number
  artist_image_url: string
  lyrics_original: string
  lyrics_translation: string
  lyrics_merged: string
  score: number
  score_breakdown: Record<string, number>
  sources_used: string[]
  llm_reasoning?: string
}

export interface ReviewItem {
  id: string
  track_id: string | null
  source_path: string
  reason: string
  best_score: number
  candidates: ScrapedCandidate[]
  note: string
  status: string
  created_at: number
  resolved_at: number | null
  track: {
    id: string
    title: string
    artist: string
    album: string
    duration_ms: number
    format: string
  } | null
}

export interface TaskItem {
  id: string
  type: string
  status: string
  progress_current: number
  progress_total: number
  message: string
  result_summary: Record<string, unknown>
  error_message: string
  edit_log_count?: number
  created_at: number
  started_at: number | null
  finished_at: number | null
}

export interface SourceConfig {
  name: string
  display_name: string
  enabled: boolean
  priority: number
  rate_limit_qps: number
  proxy: string
  cookie: string
  api_key: string
  timeout_sec: number
}

export interface RuntimeSettings {
  organize_template: string
  case_insensitive_dir_reuse: boolean
  write_sidecar_lrc: boolean
  write_album_cover_jpg: boolean
  write_album_jpg: boolean
  write_artist_images: boolean
  normalize_cover_to_jpeg: boolean
  confidence_threshold: number
  auto_write_mode: 'fill_missing' | 'overwrite_selected' | 'overwrite_all'
  bilingual_lyrics: boolean
  bilingual_tolerance_ms: number
  cache_ttl_days: number
  global_proxy: string
  acoustid_api_key: string
  llm_base_url: string
  llm_api_key: string
  llm_model: string
  llm_proxy: string
  llm_timeout_sec: number
  llm_enable_tools: boolean
  llm_web_search_provider: 'builtin' | 'tavily' | 'bocha' | 'serper' | 'searxng'
  llm_web_search_api_key: string
  llm_web_search_url: string
  watcher_enabled: boolean
  watch_music_root: boolean
  extra_watch_dirs: string[]
  watcher_debounce_sec: number
  watcher_poll_interval_sec: number
  exclude_dirs: string[]
  exclude_globs: string[]
  sources: SourceConfig[]
  watcher_status?: {
    running: boolean
    roots: string[]
  }
}

export interface LlmToolTraceItem {
  tool: string
  args: Record<string, unknown>
  result_count: number
  summary: string
  sources: { title: string; url: string; source?: string }[]
}

export interface OrganizePreviewItem {
  track_id: string
  title: string
  artist: string
  old_path: string
  new_path: string
  will_move: boolean
  conflict: boolean
}
