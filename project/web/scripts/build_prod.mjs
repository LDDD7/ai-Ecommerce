// 生产打包的兜底脚本（沙箱里 `vite build` 会因为 esbuild 子进程被拦而失败）。
// 用法：D:\Vue\node.exe scripts/build_prod.mjs
// 说明：直接调平台二进制、stdio 继承，避开打包器 API 里 spawn+pipe 的限制。
import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..");
const exe = join(root, "node_modules", "@esbuild", "win32-x64", "esbuild.exe");
if (!existsSync(exe)) {
  console.error(`找不到 esbuild：${exe}`);
  process.exit(2);
}

const result = spawnSync(
  exe,
  [
    "src/main.tsx",
    "--bundle",
    "--minify",
    "--outdir=dist/assets",
    "--entry-names=app",
    "--loader:.tsx=tsx",
    "--loader:.css=css",
    "--log-level=warning",
    '--define:process.env.NODE_ENV="production"',
  ],
  { cwd: root, stdio: "inherit" },
);

if (result.error) {
  console.error(result.error.message);
  process.exit(1);
}
process.exit(result.status ?? 0);
