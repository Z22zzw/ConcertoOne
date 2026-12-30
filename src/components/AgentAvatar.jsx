import { useEffect, useState } from "react";
import { avatarFor } from "../utils/format";

export default function AgentAvatar({ agent, imgClass, fallbackClass }) {
  const src = avatarFor(agent);
  const motion = agent?.activity?.state || agent?.status;
  const cls = ["running", "working", "idle", "blocked", "done", "unknown"].includes(motion)
    ? " cc-motion is-" + (motion === "working" ? "running" : motion) : "";
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [src]);

  const initials = String(agent?.name || agent?.id || "?").slice(0, 2).toUpperCase();

  if (!src || failed) {
    return <span className={(fallbackClass || "") + cls}>{initials}</span>;
  }

  return (
    <img
      className={(imgClass || "") + cls}
      src={src}
      alt={agent?.name || agent?.id || "agent"}
      loading="lazy"
      onError={() => setFailed(true)}
    />
  );
}
