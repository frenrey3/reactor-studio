/** Ejecutor del plan de rodaje sobre la sesión viva.
 *
 * Dos estrategias, una por motor:
 *
 * - `longlive-v2`: se guioniza toda la secuencia por adelantado con `set_shot` +
 *   `schedule_shot` / `schedule_scene_cut` (cortes frame-accurate por índice de
 *   chunk), se captura cada escena al cruzar su frontera y se pausa al terminar
 *   la última escena planificada (sin esperar los 58s completos del run).
 * - `fast-h3-omni`: se encola una escena cada vez, porque `continue_from_clip_id`
 *   exige el `clip_id` de un clip YA generado. Tras `clip_finished` se captura esa
 *   escena y se encadena la siguiente.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useReactor, useReactorMessage } from "@reactor-team/js-sdk";
import { api, referenceFileUrl } from "./api";
import { useStudio } from "./store";
import type { ShootPlan } from "./types";

interface ModelMessage {
  type?: string;
  data?: Record<string, unknown>;
}

type MessageData = Record<string, unknown>;

export interface ShootProgress {
  running: boolean;
  phase: string;
  sceneIndex: number;
  sceneCount: number;
  sceneTitle: string;
  chunksDone: number;
  chunksTotal: number | null;
  takesDone: number;
  log: string[];
}

const IDLE: ShootProgress = {
  running: false,
  phase: "en espera",
  sceneIndex: 0,
  sceneCount: 0,
  sceneTitle: "—",
  chunksDone: 0,
  chunksTotal: null,
  takesDone: 0,
  log: [],
};

const CLIP_TIMEOUT_MS = 240_000;

interface QueueEntry {
  command: string;
  scene_id: string;
  scene_title: string;
  data: MessageData;
  reference_ids: string[];
  audio_reference_ids: string[];
  first_frame_id: string | null;
  last_frame_id: string | null;
  continues_previous: boolean;
}

interface ShotEntry {
  command: string;
  scene_id: string;
  scene_title: string;
  at_session_chunk: number;
  chunks: number;
  data: MessageData;
}

export function useShoot(model: string, onTakeCaptured?: (takeId: string) => void) {
  const { status, sendCommand, uploadFile } = useReactor((state) => ({
    status: state.status,
    sendCommand: state.sendCommand,
    uploadFile: state.uploadFile,
  }));
  const { session, setNotice, setError, refresh } = useStudio();
  const [progress, setProgress] = useState<ShootProgress>(IDLE);

  const waitersRef = useRef<Map<string, Array<(data: MessageData) => void>>>(new Map());
  const boundariesRef = useRef<Array<{ sceneId: string; title: string; endChunk: number; seconds: number }>>([]);
  const capturedRef = useRef<Set<string>>(new Set());
  const boundaryCapturesRef = useRef<Set<Promise<void>>>(new Set());
  const plannedDoneRef = useRef<{ targetChunk: number; resolve: () => void } | null>(null);
  const runningRef = useRef(false);
  const abortRef = useRef(false);
  const onTakeCapturedRef = useRef(onTakeCaptured);
  onTakeCapturedRef.current = onTakeCaptured;

  const log = useCallback((line: string) => {
    setProgress((previous) => ({
      ...previous,
      log: [...previous.log, `${new Date().toLocaleTimeString()} · ${line}`].slice(-60),
    }));
  }, []);

  const waitFor = useCallback((type: string, timeoutMs: number) => {
    return new Promise<MessageData>((resolve, reject) => {
      const list = waitersRef.current.get(type) ?? [];
      const timer = window.setTimeout(() => {
        const current = waitersRef.current.get(type) ?? [];
        waitersRef.current.set(type, current.filter((item) => item !== settle));
        reject(new Error(`Tiempo de espera agotado esperando '${type}'.`));
      }, timeoutMs);

      function settle(data: MessageData) {
        window.clearTimeout(timer);
        resolve(data);
      }

      list.push(settle);
      waitersRef.current.set(type, list);
    });
  }, []);

  const handleBoundary = useCallback(
    async (sessionChunk: number) => {
      const due = boundariesRef.current.filter(
        (item) => sessionChunk >= item.endChunk && !capturedRef.current.has(item.sceneId),
      );
      if (due.length === 0 || !runningRef.current) return;
      for (const boundary of due) {
        capturedRef.current.add(boundary.sceneId);
        log(`Frontera alcanzada en chunk ${sessionChunk}: guardando MP4 de «${boundary.title}» (${boundary.seconds}s)…`);
        try {
          const result = await api.captureTake(boundary.sceneId, boundary.seconds, true);
          setProgress((previous) => ({ ...previous, takesDone: previous.takesDone + 1 }));
          await refresh();
          if (result?.take?.id) {
            onTakeCapturedRef.current?.(result.take.id);
          }
        } catch (error) {
          setError(error instanceof Error ? error.message : String(error));
        }
      }
    },
    [log, refresh, setError],
  );

  useReactorMessage((raw: unknown) => {
    const message = raw as ModelMessage;
    const type = message.type;
    if (!type) return;
    const data = (message.data ?? {}) as MessageData;

    const waiters = waitersRef.current.get(type);
    if (waiters && waiters.length > 0) {
      waitersRef.current.set(type, []);
      for (const settle of waiters) settle(data);
    }

    if (type === "chunk_complete") {
      const sessionChunk = Number(data.session_chunk ?? 0);
      setProgress((previous) => ({ ...previous, chunksDone: sessionChunk }));
      const capture = handleBoundary(sessionChunk);
      boundaryCapturesRef.current.add(capture);
      void capture.then(
        () => boundaryCapturesRef.current.delete(capture),
        () => boundaryCapturesRef.current.delete(capture),
      );
      if (plannedDoneRef.current && sessionChunk >= plannedDoneRef.current.targetChunk) {
        const finish = plannedDoneRef.current.resolve;
        plannedDoneRef.current = null;
        finish();
      }
    }
    if (type === "generation_started") {
      setProgress((previous) => ({
        ...previous,
        chunksTotal: Number(data.chunk_num ?? 0) || null,
        phase: "generando",
      }));
      log(`Run iniciado: ${String(data.chunk_num ?? "?")} chunks / ${String(data.frame_num ?? "?")} frames.`);
    }
    if (type === "generation_complete") {
      log(`Run completo (${String(data.total_chunks ?? "?")} chunks).`);
      setProgress((previous) => ({ ...previous, phase: "run completo" }));
      if (plannedDoneRef.current) {
        const finish = plannedDoneRef.current.resolve;
        plannedDoneRef.current = null;
        finish();
      }
    }
    if (type === "command_error") {
      const reason = String(data.reason ?? "motivo desconocido");
      log(`COMANDO RECHAZADO (${String(data.command ?? "?")}): ${reason}`);
      setError(`Reactor rechazó ${String(data.command ?? "un comando")}: ${reason}`);
    }
    if (type === "clip_generated") {
      const clip = (data.clip ?? {}) as MessageData;
      log(`Clip generado: ${String(clip.clip_id ?? "?").slice(0, 8)} (${String(clip.seconds ?? "?")}s).`);
    }
    if (type === "clip_finished") {
      const clip = (data.clip ?? {}) as MessageData;
      log(`Clip reproducido: ${String(clip.clip_id ?? "?").slice(0, 8)} · enviados ${String(data.seconds_sent ?? "?")}s.`);
    }
  });

  const uploadReferences = useCallback(
    async (ids: string[]) => {
      const refs = [];
      for (const id of ids) {
        const response = await fetch(referenceFileUrl(id));
        if (!response.ok) throw new Error(`No se pudo leer la referencia ${id.slice(0, 8)}.`);
        const blob = await response.blob();
        refs.push(await uploadFile(blob, { name: id }));
      }
      return refs;
    },
    [uploadFile],
  );

  const reset = useCallback(() => {
    boundariesRef.current = [];
    capturedRef.current = new Set();
    boundaryCapturesRef.current = new Set();
    plannedDoneRef.current = null;
    waitersRef.current = new Map();
    setProgress(IDLE);
  }, []);

  const runLonglive = useCallback(
    async (plan: ShootPlan) => {
      const entries = plan.plan as unknown as ShotEntry[];
      let cursor = 0;
      for (const entry of entries) {
        const chunks = entry.chunks;
        boundariesRef.current.push({
          sceneId: entry.scene_id,
          title: entry.scene_title,
          endChunk: cursor + chunks,
          seconds: Number((chunks * 1.2083).toFixed(3)),
        });
        cursor += chunks;
      }

      const targetChunk = cursor;
      const plannedDone = new Promise<void>((resolve, reject) => {
        const timer = window.setTimeout(() => {
          plannedDoneRef.current = null;
          reject(new Error("Tiempo de espera agotado esperando los chunks del plan."));
        }, CLIP_TIMEOUT_MS);
        plannedDoneRef.current = {
          targetChunk,
          resolve: () => {
            window.clearTimeout(timer);
            resolve();
          },
        };
      });

      const opening = entries[0];
      setProgress((previous) => ({
        ...previous,
        sceneCount: entries.length,
        sceneIndex: 1,
        sceneTitle: opening.scene_title,
        chunksTotal: targetChunk,
        phase: "preparando",
      }));

      await sendCommand(opening.command, opening.data);
      log(`Plano inicial: «${opening.scene_title}» (${targetChunk} chunks planificados).`);
      await sendCommand("start", {});

      for (const entry of entries.slice(1)) {
        if (abortRef.current) return;
        await sendCommand(entry.command, entry.data);
        log(`Programado ${entry.command} en chunk ${entry.at_session_chunk}: «${entry.scene_title}».`);
      }
      setProgress((previous) => ({ ...previous, phase: "rodando" }));

      await plannedDone;
      // Pausa el stream al completar las escenas planificadas para no seguir generando hasta los 58s.
      try {
        await sendCommand("pause", {});
      } catch {
        // Si el run ya terminó por su cuenta, ignoramos el rechazo de pause.
      }
      setProgress((previous) => ({ ...previous, phase: "guardando MP4" }));
      while (boundaryCapturesRef.current.size > 0) {
        await Promise.all([...boundaryCapturesRef.current]);
      }
    },
    [log, sendCommand],
  );

  const runOmni = useCallback(
    async (plan: ShootPlan) => {
      const entries = plan.plan as unknown as QueueEntry[];
      if (plan.aspect) {
        await sendCommand("set_canvas", { aspect: plan.aspect });
        log(`Canvas fijado a ${plan.aspect} (${plan.resolution}).`);
      }
      await sendCommand("set_autoplay", { enabled: true });
      await sendCommand("set_flush_on_clip_end", { enabled: false });

      let lastClipId: string | null = null;
      for (let index = 0; index < entries.length; index += 1) {
        if (abortRef.current) return;
        const entry = entries[index];
        setProgress((previous) => ({
          ...previous,
          sceneCount: entries.length,
          sceneIndex: index + 1,
          sceneTitle: entry.scene_title,
          phase: "encolando",
        }));

        const data: MessageData = { ...entry.data };
        if (entry.reference_ids.length > 0) {
          data.reference_images = await uploadReferences(entry.reference_ids);
        }
        if (entry.audio_reference_ids.length > 0) {
          data.reference_audios = await uploadReferences(entry.audio_reference_ids);
        }
        if (entry.first_frame_id) {
          data.first_frame_image = (await uploadReferences([entry.first_frame_id]))[0];
        }
        if (entry.last_frame_id) {
          data.last_frame_image = (await uploadReferences([entry.last_frame_id]))[0];
        }
        if (entry.continues_previous && lastClipId) {
          data.continue_from_clip_id = lastClipId;
        } else {
          delete data.continue_from_clip_id;
          delete data.continue_mode;
        }

        log(`Encolando «${entry.scene_title}» (${String(data.seconds ?? "?")}s)…`);
        const queued = waitFor("clip_generated", CLIP_TIMEOUT_MS);
        const finished = waitFor("clip_finished", CLIP_TIMEOUT_MS);
        await sendCommand("enqueue", data);

        const generated = await queued;
        const clip = (generated.clip ?? {}) as MessageData;
        lastClipId = typeof clip.clip_id === "string" ? clip.clip_id : null;

        setProgress((previous) => ({ ...previous, phase: "reproduciendo" }));
        const done = await finished;
        const seconds = Number(((done.clip ?? {}) as MessageData).seconds ?? data.seconds ?? 8);

        setProgress((previous) => ({ ...previous, phase: "guardando MP4" }));
        log(`Guardando MP4 de «${entry.scene_title}» (${seconds}s)…`);
        const captured = await api.captureTake(entry.scene_id, seconds, true);
        setProgress((previous) => ({ ...previous, takesDone: previous.takesDone + 1 }));
        await refresh();
        if (captured?.take?.id) {
          onTakeCapturedRef.current?.(captured.take.id);
        }
      }
    },
    [log, refresh, sendCommand, uploadReferences, waitFor],
  );

  const startShoot = useCallback(
    async (sceneIds?: string[]) => {
      if (status !== "ready") {
        setNotice("La sesión debe estar en READY antes de rodar.");
        return;
      }
      if (!session?.attached) {
        setNotice(
          "El grabador del backend todavía se está adjuntando. Espera unos segundos antes de rodar para que se guarde el MP4.",
        );
        return;
      }
      if (runningRef.current) return;

      let plan: ShootPlan | undefined;
      try {
        plan = await api.shootPlan(model, sceneIds);
      } catch (error) {
        setError(error instanceof Error ? error.message : String(error));
        return;
      }

      reset();
      runningRef.current = true;
      abortRef.current = false;
      setProgress({ ...IDLE, running: true, phase: "iniciando", sceneCount: plan.scene_count });
      log(
        `Rodaje de ${plan.scene_count} escena(s) · ${plan.total_video_seconds}s de vídeo · ` +
          (plan.estimated_usd !== null ? `~$${plan.estimated_usd.toFixed(4)}` : "coste desconocido"),
      );

      try {
        const spec = plan.plan[0];
        if (spec && spec.command === "enqueue") await runOmni(plan);
        else await runLonglive(plan);
        setProgress((previous) => ({ ...previous, phase: "completado", running: false }));
        log("Rodaje terminado y toma(s) guardadas en MP4.");
        setNotice("Rodaje terminado: toma guardada en MP4 y lista en el monitor / pestaña Tomas.");
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        setError(message);
        log(`FALLO: ${message}`);
        setProgress((previous) => ({ ...previous, phase: "fallido", running: false }));
      } finally {
        runningRef.current = false;
        await refresh();
      }
    },
    [log, model, reset, runLonglive, runOmni, session?.attached, setError, setNotice, status, refresh],
  );

  const abort = useCallback(() => {
    abortRef.current = true;
    runningRef.current = false;
    if (plannedDoneRef.current) {
      plannedDoneRef.current.resolve();
      plannedDoneRef.current = null;
    }
    setProgress((previous) => ({ ...previous, running: false, phase: "interrumpido" }));
    log("Rodaje interrumpido por el operador.");
  }, [log]);

  useEffect(() => {
    if (status === "disconnected") reset();
  }, [status, reset]);

  return {
    progress,
    startShoot,
    abort,
    recorderReady: Boolean(session?.attached),
    canShoot: status === "ready" && Boolean(session?.attached) && !runningRef.current,
  };
}
