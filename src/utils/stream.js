import { useEffect, useRef, useState } from "react";

/**
 * Subscribe to /api/stream (SSE) for real-time tasks, chat, and agents updates.
 * Automatically falls back to polling when disconnected.
 */
export function useConcertoStream({ enabled = true, onTasks, onClawhunt, onAgents, onChat } = {}) {
  const [connected, setConnected] = useState(false);
  const handlersRef = useRef({ onTasks, onClawhunt, onAgents, onChat });
  handlersRef.current = { onTasks, onClawhunt, onAgents, onChat };

  useEffect(() => {
    if (!enabled || typeof window === "undefined" || typeof window.EventSource === "undefined") {
      setConnected(false);
      return undefined;
    }

    let closed = false;
    const es = new window.EventSource("/api/stream", { withCredentials: true });

    const markOpen = () => {
      if (!closed) setConnected(true);
    };
    const markError = () => {
      if (!closed) setConnected(false);
    };

    es.onopen = markOpen;
    es.onerror = markError;
    es.addEventListener("hello", markOpen);
    es.addEventListener("tasks", () => handlersRef.current.onTasks?.());
    es.addEventListener("marketplace", () => handlersRef.current.onClawhunt?.());
    es.addEventListener("chat", () => handlersRef.current.onChat?.());
    es.addEventListener("agents", () => handlersRef.current.onAgents?.());

    return () => {
      closed = true;
      setConnected(false);
      try {
        es.close();
      } catch {
        // ignore
      }
    };
  }, [enabled]);

  return { connected };
}
