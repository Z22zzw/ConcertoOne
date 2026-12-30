import { useEffect, useState } from "react";

export function Preview({ file, media, remove }) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    if (!file) return;
    const src = URL.createObjectURL(file);
    setUrl(src);
    return () => URL.revokeObjectURL(src);
  }, [file]);
  const src = media ? `/api/chat/media/${media.id}` : url;
  if (!src) return null;
  const video = (media || file).type.startsWith("video/");
  return (
    <div className="cc-preview">
      {video ? <video controls playsInline preload="metadata" src={src} /> :
        <a href={src} target="_blank" rel="noreferrer"><img src={src} alt={file?.name || "图片附件"} loading="lazy" /></a>}
      {remove && <button type="button" aria-label="移除附件" onClick={remove}>×</button>}
    </div>
  );
}

export function addFiles(list, files, showToast) {
  const next = [...list];
  for (const file of files) {
    if (next.length >= 4) {
      showToast("每条消息最多 4 个附件", true);
      break;
    }
    if (!/^((image\/(png|jpeg|gif|webp))|(video\/(webm|mp4|quicktime)))$/.test(file.type) ||
        !file.size || file.size > 24 * 1024 * 1024) {
      showToast("请选择 24 MiB 内的图片或 MP4、WebM、MOV 视频", true);
      continue;
    }
    next.push(file);
  }
  return next;
}
