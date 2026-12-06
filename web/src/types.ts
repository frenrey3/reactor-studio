/** Tipos que reflejan el JSON del backend Python (reactor_studio). */

export type CutKind = "soft" | "hard";
export type Continuation = "none" | "latent" | "frame";
export type TakeStatus =
  | "queued"
  | "generating"
  | "capturing"
  | "completed"
  | "failed"
  | "cancelled";

export interface ModelSpec {
  id: string;
  slug: string;
  label: string;
  tier: string;
  description: string;
  vendor: string;
  resolutions: string[];
  default_resolution: string;
  resolution_labels: Record<string, string>;
  fps: number;
  durations: number[];
  default_duration: number;
  duration_semantics: "stream_window" | "clip_seconds";
  supports_audio: boolean;
  supports_references: boolean;
  supports_keyframes: boolean;
  supports_continuation: boolean;
  supports_queue: boolean;
  supports_canvas: boolean;
  aspects?: string[];
  default_aspect?: string;
  max_references: number;
  max_audio_references: number;
  continuations?: string[];
  default_continuation?: string;
  retained_clips?: number;
  max_metadata_chars?: number;
  commands: string[];
  video_track: string;
  audio_track: string | null;
  credits_per_sec: number;
  usd_per_sec: number;
  chunk_frames?: number;
  chunk_seconds?: number;
  run_chunks?: number;
  run_frames?: number;
  run_seconds?: number;
}

export interface Scene {
  id: string;
  title: string;
  prompt: string;
  model: string;
  duration: number;
  resolution: string;
  fps: number;
  seed: number | null;
  cut: CutKind;
  continuation: Continuation;
  reference_ids: string[];
  audio_reference_ids: string[];
  first_frame_id: string | null;
  last_frame_id: string | null;
  generate_audio: boolean;
  notes: string;
}

export interface Take {
  id: string;
  scene_id: string;
  scene_title: string;
  model: string;
  model_label: string;
  session_id: string | null;
  clip_id: string | null;
  duration: number;
  resolution: string;
  metadata: string;
  status: TakeStatus;
  output_path: string | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  ready_seconds: number | null;
  usd_spent: number | null;
  credits_spent: number | null;
  has_video: boolean;
  video_url: string | null;
  video_filename: string | null;
  supports_audio: boolean;
  video_deleted?: boolean;
}

export interface Reference {
  id: string;
  filename: string;
  mime: string;
  media: "image" | "audio";
  size_bytes: number;
  label: string;
  kind: string;
  source_name: string;
  timestamp_sec: number | null;
  width: number | null;
  height: number | null;
  created_at: string;
  url: string;
  exists: boolean;
}

export interface TelemetryEntry {
  seq: number;
  timestamp: string;
  level: "INFO" | "OK" | "WARN" | "ERROR" | string;
  source: string;
  message: string;
}

export interface SessionCost {
  rate_usd_per_sec: number | null;
  ready_seconds: number;
  spent_usd: number | null;
  remaining_usd: number | null;
  ceiling_usd: number;
}

export interface ConnectionStats {
  rtt_ms: number | null;
  jitter_s: number | null;
  packet_loss_ratio: number | null;
  frames_per_second: number | null;
  incoming_bitrate_bps: number | null;
  candidate_type: string | null;
  relay_protocol: string | null;
  bytes_received?: number | null;
}

export interface SessionSnapshot {
  attached: boolean;
  session_id: string | null;
  model: string | null;
  reactor_configured: boolean;
  idle_for_seconds: number;
  idle_limit_seconds: number;
  session_cap_seconds: number;
  cost: SessionCost;
  connection?: ConnectionStats | null;
  recorder?: {
    frames: number;
    messages: Record<string, number>;
    last_error: string | null;
  };
}

export interface StudioState {
  schema_version: number;
  scenes: Scene[];
  takes: Take[];
  references: Reference[];
  character_bible: string;
}

export interface PresetItem {
  label: string;
  snippet: string;
}

export interface PresetGroup {
  category: string;
  items: PresetItem[];
}

export interface Capabilities {
  reactor_configured: boolean;
  meta_configured: boolean;
  meta_model: string | null;
  models: ModelSpec[];
  default_model: string;
  resolution_labels: Record<string, string>;
  assistant_tasks: string[];
  presets: PresetGroup[];
  limits: {
    max_prompt_chars: number;
    max_bible_chars: number;
    max_vision_references: number;
  };
}

export interface Bootstrap {
  version: string;
  state: StudioState;
  capabilities: Capabilities;
  session: SessionSnapshot;
  telemetry: TelemetryEntry[];
}

export type PlanEntry =
  | {
      command: "enqueue";
      scene_id: string;
      scene_title: string;
      data: Record<string, unknown>;
      reference_ids: string[];
      audio_reference_ids: string[];
      first_frame_id: string | null;
      last_frame_id: string | null;
      continues_previous: boolean;
    }
  | {
      command: "set_shot" | "scene_cut" | "schedule_shot" | "schedule_scene_cut";
      scene_id: string;
      scene_title: string;
      at_session_chunk: number;
      chunks: number;
      data: Record<string, unknown>;
    };

export interface ShootPlan {
  model: string;
  model_label: string;
  resolution: string;
  aspect: string | null;
  scene_count: number;
  total_video_seconds: number;
  estimated_usd: number | null;
  rate_usd_per_sec: number | null;
  run_seconds: number | null;
  plan: PlanEntry[];
}

export interface ReactorLiveSession {
  session_id: string;
  model: string;
  state: string;
  created_at: string;
  updated_at: string;
}

export interface AssistantResult {
  raw: string;
  analysis: string;
  proposed_bible: string;
  proposed_prompt: string;
  proposed_negative_prompt?: string;
  model: string;
  reference_count: number;
  scene_id: string;
  original_prompt: string;
}

export interface ScriptPreview {
  filename: string;
  format: string;
  scene_count: number;
  bible_excerpt: string;
  model: string;
  scenes: Array<{ title: string; prompt: string; duration: number; model: string }>;
}
