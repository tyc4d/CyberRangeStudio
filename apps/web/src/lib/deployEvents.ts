// Live deployment stages over WebSocket. The server sends what really happened; nothing here estimates progress.
import { useEffect, useRef, useState } from "react";
import { getAuthToken } from "./api";

export type StageStatus = "started" | "ok" | "failed";
interface Base { seq: number; run_id: string; action: "up" | "reset"; backend: string; ts: string }
export type DeployEvent =
  | (Base & { type: "run_started"; stages: string[] })
  | (Base & { type: "stage"; stage: string; status: StageStatus; has_detail?: boolean })
  | (Base & { type: "run_finished"; ok: boolean; state: string; already_running?: boolean });

const RETRY_MIN = 2000, RETRY_MAX = 30000;

/** Events of the scenario's current or last run. `connected` is false while the socket is down: then the events may be old. */
export function useDeployEvents(scenarioId: string, onEvent: (e: DeployEvent) => void) {
  const [events, setEvents] = useState<DeployEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const cb = useRef(onEvent);
  cb.current = onEvent;

  useEffect(() => {
    let stopped = false, wait = RETRY_MIN, timer = 0, socket: WebSocket | null = null;
    setEvents([]);
    setConnected(false);
    const open = () => {
      if (stopped) return;
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      try {
        // The server takes the session from the subprotocol offer (a browser cannot set a header on a socket),
        // so the token is never in the URL.
        const token = getAuthToken();
        socket = new WebSocket(`${scheme}://${location.host}/api/deploy/${encodeURIComponent(scenarioId)}/events`, token ? ["cr-session", token] : undefined);
      } catch { return; } // sockets are not available here: the page keeps polling
      socket.onmessage = (m) => {
        if (stopped) return;
        const msg = JSON.parse(String(m.data)) as { type: "replay"; events: DeployEvent[] } | DeployEvent;
        if (msg.type === "replay") {
          // The server's history replaces ours, also when it is empty (the API was restarted).
          wait = RETRY_MIN;
          setConnected(true);
          setEvents(msg.events);
        } else {
          setEvents((old) => (msg.type === "run_started" ? [...unfinished(old), msg] : [...old, msg]));
          cb.current(msg);
        }
      };
      socket.onclose = () => {
        if (stopped) return;
        setConnected(false);
        timer = window.setTimeout(open, wait);
        wait = Math.min(wait * 2, RETRY_MAX);
      };
    };
    open();
    return () => { stopped = true; clearTimeout(timer); socket?.close(); };
  }, [scenarioId]);

  return { events, connected };
}

const unfinished = (events: DeployEvent[]) => {
  const ended = new Set(events.filter((e) => e.type === "run_finished").map((e) => e.run_id));
  return events.filter((e) => !ended.has(e.run_id));
};

/** `hasDetail`: the server keeps a text for this stage; it is read over HTTP, never from the socket. */
export interface StageView { id: string; state: "waiting" | "running" | "ok" | "failed" | "skipped"; hasDetail?: boolean; seconds?: number }
export interface RunView { runId: string; action: "up" | "reset"; startedAt: string; active: boolean; ok?: boolean; planned: boolean; alreadyRunning: boolean; stages: StageView[] }

/** The run to show: the oldest unfinished one (a second run waits for it), otherwise the last. */
export function currentRun(events: DeployEvent[]): RunView | null {
  const starts = events.filter((e): e is Extract<DeployEvent, { type: "run_started" }> => e.type === "run_started");
  const start = starts.find((s) => unfinished(events).some((e) => e.run_id === s.run_id)) ?? starts[starts.length - 1];
  if (!start) return null;
  const mine = events.filter((e) => e.run_id === start.run_id);
  const end = mine.find((e): e is Extract<DeployEvent, { type: "run_finished" }> => e.type === "run_finished");
  const steps = mine.filter((e): e is Extract<DeployEvent, { type: "stage" }> => e.type === "stage");
  // Stages outside the plan (cleanup after a failure) appear only when they happen.
  const ids = [...new Set([...start.stages, ...steps.map((s) => s.stage)])];
  const reached = Math.max(-1, ...steps.map((s) => start.stages.indexOf(s.stage)));
  const stages = ids.map((id): StageView => {
    const own = steps.filter((s) => s.stage === id);
    const last = own[own.length - 1];
    if (!last) return { id, state: end || start.stages.indexOf(id) < reached ? "skipped" : "waiting" };
    if (last.status === "started") return { id, state: "running" };
    const began = own.filter((s) => s.status === "started").pop();
    return {
      id, state: last.status, hasDetail: last.has_detail === true,
      seconds: began ? Math.max(0, Math.round((Date.parse(last.ts) - Date.parse(began.ts)) / 1000)) : undefined,
    };
  });
  return { runId: start.run_id, action: start.action, startedAt: start.ts, active: !end, ok: end?.ok, planned: end?.state === "planned", alreadyRunning: end?.already_running === true, stages };
}
