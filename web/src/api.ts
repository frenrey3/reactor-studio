/** Cliente HTTP del backend local. Todas las rutas son relativas: mismo origen. */

import type {
  AssistantResult,
  Bootstrap,
  ReactorLiveSession,
  Reference,
  Scene,
  ScriptPreview,
  SessionSnapshot,
  ShootPlan,
  Take,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(message: string, status: number, code: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }
  if (!response.ok) {
    const detail = (payload as { error?: string; code?: string } | null) ?? {};
    throw new ApiError(
      detail.error || `Error ${response.status} en ${path}`,
      response.status,
      detail.code || "http_error",
    );
  }
  return payload as T;
}

const get = <T>(path: string) => request<T>("GET", path);
const post = <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {});
const put = <T>(path: string, body?: unknown) => request<T>("PUT", path, body ?? {});
const patch = <T>(path: string, body?: unknown) => request<T>("PATCH", path, body ?? {});
const del = <T>(path: string) => request<T>("DELETE", path);

export const api = {
  bootstrap: () => get<Bootstrap>("/api/bootstrap"),
  state: () => get<{ scenes: Scene[]; takes: Take[]; references: Reference[] }>("/api/state"),
  reloadCredentials: () => post<Bootstrap>("/api/credentials/reload"),

  // Sesión Reactor en vivo
  sessionToken: (model: string, session_id?: string) =>
    post<{ jwt: string; expires_at: number | null; model: string; session_id?: string }>(
      "/api/session/token",
      session_id ? { model, session_id } : { model },
    ),
  sessionAttach: (session_id: string, model: string) =>
    post<SessionSnapshot>("/api/session/attach", { session_id, model }),
  sessionHeartbeat: () => post<SessionSnapshot>("/api/session/heartbeat"),
  sessionDetach: (terminate = false) =>
    post<{ detached: boolean; reason: string }>("/api/session/detach", { terminate }),
  sessionTerminate: () => post<{ terminated: boolean }>("/api/session/terminate"),

  // Sesiones vivas de la cuenta Reactor (ocupan el cupo concurrente)
  reactorSessions: () => get<{ sessions: ReactorLiveSession[] }>("/api/reactor/sessions"),
  terminateReactorSession: (session_id: string, model: string) =>
    post<{ terminated: string }>(`/api/reactor/sessions/${session_id}/terminate`, { model }),

  // Rodaje
  shootPlan: (model: string, scene_ids?: string[]) =>
    post<ShootPlan>("/api/shoot-plan", { model, scene_ids }),
  shootBatch: (model: string, confirmed: boolean, scene_ids?: string[]) =>
    post<{
      session_id: string | null;
      takes: Take[];
      ready_seconds: number;
      spent_usd: number | null;
      warnings: string[];
    }>("/api/shoot-batch", scene_ids ? { model, confirmed, scene_ids } : { model, confirmed }),
  captureTake: (scene_id: string, seconds: number | null, confirmed: boolean) =>
    post<{ take: Take }>("/api/takes", { scene_id, seconds, confirmed }),
  captureSession: (scene_id: string, confirmed: boolean) =>
    post<{ take: Take }>("/api/takes/full", { scene_id, confirmed }),
  assignTake: (take_id: string, scene_id: string) =>
    post<{ take: Take }>(`/api/takes/${take_id}/assign`, { scene_id }),
  openTake: (take_id: string) => post<{ opened: string }>(`/api/takes/${take_id}/open`),
  deleteTakeVideo: (take_id: string) => del<{ take: Take }>(`/api/takes/${take_id}/video`),
  deleteTake: (take_id: string) => del<{ deleted_id: string }>(`/api/takes/${take_id}`),

  // Escenas
  createScene: (title?: string, duplicate_from_id?: string) =>
    post<{ scene: Scene }>("/api/scenes", { title, duplicate_from_id }),
  updateScene: (id: string, patchBody: Record<string, unknown>) =>
    patch<{ scene: Scene; notice: string | null }>(`/api/scenes/${id}`, patchBody),
  deleteScene: (id: string) => del<{ deleted_id: string }>(`/api/scenes/${id}`),
  reorderScenes: (scene_ids: string[]) =>
    put<{ scenes: Scene[] }>("/api/scenes/reorder", { scene_ids }),
  saveBible: (character_bible: string) => put<{ character_bible: string }>("/api/bible", { character_bible }),

  // Referencias
  addReference: (payload: {
    data_uri: string;
    label?: string;
    kind?: string;
    source_name?: string;
    timestamp_sec?: number | null;
    width?: number | null;
    height?: number | null;
  }) => post<{ reference: Reference }>("/api/references", payload),
  deleteReference: (id: string) => del<{ deleted_id: string }>(`/api/references/${id}`),

  // Guiones
  previewScript: (filename: string, content: string, model: string) =>
    post<ScriptPreview>("/api/scripts/preview", { filename, content, model }),
  importScript: (payload: {
    filename: string;
    content: string;
    target: "scenes" | "bible" | "both";
    model: string;
    replace_empty_scene?: boolean;
  }) =>
    post<{ imported_scenes: Scene[]; bible_updated: boolean; filename: string; format: string }>(
      "/api/scripts/import",
      payload,
    ),

  // Asistente Meta
  consultAssistant: (payload: {
    scene_id: string;
    task: string;
    question: string;
    character_bible?: string | null;
    reference_ids?: string[];
    confirmed: boolean;
  }) => post<AssistantResult>("/api/assistant/consult", payload),
  applyAssistantPrompt: (payload: {
    scene_id: string;
    expected_original_prompt: string;
    proposed_prompt: string;
    confirmed: boolean;
  }) => post<{ scene: Scene }>("/api/assistant/apply", payload),
};

export function referenceFileUrl(id: string): string {
  return `/api/references/${id}/file`;
}

export function takeVideoUrl(id: string): string {
  return `/api/takes/${id}/video`;
}

export function takeDownloadUrl(id: string): string {
  return `/api/takes/${id}/video?download=1`;
}

/** Lee un archivo local como Data URI, que es lo que espera la bóveda de referencias. */
export function fileToDataUri(file: File | Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("No se pudo leer el archivo."));
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.readAsDataURL(file);
  });
}
