import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/**
 * Serves repository `assets/` during `vite dev` and copies avatar images
 * into `dist/assets/` on build without moving original asset paths.
 */
function copyRootAssetsPlugin() {
  const srcDir = path.resolve(process.cwd(), "assets");
  return {
    name: "copy-root-assets",
    configureServer(server) {
      server.middlewares.use("/assets", (req, res, next) => {
        const rel = decodeURIComponent((req.url || "").split("?")[0]).replace(/^\/+/, "");
        const target = path.resolve(srcDir, rel);
        if (!target.startsWith(srcDir + path.sep) || !fs.existsSync(target) || !fs.statSync(target).isFile()) {
          return next();
        }
        const ext = path.extname(target).toLowerCase();
        const mime = ext === ".jpg" || ext === ".jpeg" ? "image/jpeg" : ext === ".png" ? "image/png" : "application/octet-stream";
        res.setHeader("Content-Type", mime);
        fs.createReadStream(target).pipe(res);
      });
    },
    closeBundle() {
      const destDir = path.resolve(process.cwd(), "dist", "assets");
      if (!fs.existsSync(srcDir)) return;
      fs.mkdirSync(destDir, { recursive: true });
      const walk = (src, dest) => {
        fs.mkdirSync(dest, { recursive: true });
        for (const name of fs.readdirSync(src)) {
          const sf = path.join(src, name), df = path.join(dest, name);
          if (fs.statSync(sf).isDirectory()) walk(sf, df);
          else { fs.copyFileSync(sf, df); fs.chmodSync(df, 0o644); }
        }
      };
      walk(srcDir, destDir);
    }
  };
}

export default defineConfig({
  plugins: [react(), copyRootAssetsPlugin()],
  build: {
    outDir: "dist",
    emptyOutDir: true
  },
  server: {
    proxy: {
      "/api": process.env.CONCERTO_API || "http://127.0.0.1:18110",
      "/agent-api": process.env.CONCERTO_API || "http://127.0.0.1:18110",
      "/join": process.env.CONCERTO_API || "http://127.0.0.1:18110",
      "/healthz": process.env.CONCERTO_API || "http://127.0.0.1:18110"
    }
  },
  preview: {
    proxy: {
      "/api": process.env.CONCERTO_API || "http://127.0.0.1:18110",
      "/agent-api": process.env.CONCERTO_API || "http://127.0.0.1:18110",
      "/join": process.env.CONCERTO_API || "http://127.0.0.1:18110",
      "/healthz": process.env.CONCERTO_API || "http://127.0.0.1:18110"
    }
  }
});
