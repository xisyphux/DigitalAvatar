import { useSyncExternalStore } from "react";
import type { SessionController, SessionState } from "../lib/sessionController.js";

export function useSessionState(controller: SessionController): SessionState {
  return useSyncExternalStore(controller.subscribe, controller.getSnapshot);
}
