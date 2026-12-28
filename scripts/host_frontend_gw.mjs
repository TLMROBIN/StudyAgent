// 网关子路径适配服务器：托管 frontend/dist + 代理 /api → 127.0.0.1:8001。
//
// 为什么需要它：云电脑网关按 /<端口>/ 路径分发时会剥掉前缀（stripPrefix）转发，
// 服务器侧永远看到裸路径；而 vite/构建产物默认按 / 发出根绝对资源引用，
// 浏览器会绕过 /<端口>/ 前缀去请求 /assets/...，在网关上 404 → 页面空白。
// 解决：用 VITE_PUBLIC_BASE=/8098/ 构建一次（host_dev.sh frontend-gw 已做），
// 产物内全部 URL 自带 /8098/ 前缀，浏览器经网关回环时前缀被剥掉，本服务器按裸路径响应。
//
// 仅服务本地适配，不改变任何业务逻辑；零第三方依赖。SSE（/api/chat/stream）以流式管道直通。
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DIST = path.resolve(HERE, '../frontend/dist');
const API_HOST = process.env.BACKEND_HOST || '127.0.0.1';
const API_PORT = Number(process.env.BACKEND_PORT || 8001);
const PORT = Number(process.env.FRONT_PORT || 8098);

const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript',
  '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif',
  '.webp': 'image/webp', '.ico': 'image/x-icon', '.woff': 'font/woff', '.woff2': 'font/woff2',
  '.ttf': 'font/ttf', '.map': 'application/json',
};

function proxyToBackend(req, res) {
  const headers = { ...req.headers, host: `${API_HOST}:${API_PORT}` };
  // 网关适配：平台边缘会改写 Authorization 头（Bearer sit_...），浏览器真实 JWT 到不了后端。
  // 前端（VITE_TOKEN_COOKIE=1 构建）把令牌同时放进 studyagent-token cookie，
  // 这里将其提升回标准 Authorization 头（cookie 由用户浏览器携带，边缘不碰它）。
  const m = /(?:^|;\s*)studyagent-token=([^;]+)/.exec(req.headers.cookie || '');
  if (m && m[1]) headers.authorization = `Bearer ${m[1]}`;
  const upstream = http.request(
    { host: API_HOST, port: API_PORT, path: req.url, method: req.method, headers },
    (up) => { res.writeHead(up.statusCode || 502, up.headers); up.pipe(res); },
  );
  upstream.on('error', () => { if (!res.headersSent) { res.writeHead(502, { 'content-type': 'text/plain; charset=utf-8' }); } res.end('Bad Gateway (backend down?)'); });
  req.pipe(upstream);
}

const server = http.createServer((req, res) => {
  const pathname = decodeURIComponent((req.url || '/').split('?')[0]);
  if (pathname === '/api' || pathname.startsWith('/api/') || pathname === '/health') {
    proxyToBackend(req, res);
    return;
  }
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    res.writeHead(405, { 'content-type': 'text/plain; charset=utf-8' });
    res.end('Method Not Allowed');
    return;
  }
  let file = path.resolve(DIST, pathname.replace(/^\/+/, '') || 'index.html');
  if (file !== DIST && !file.startsWith(DIST + path.sep)) { // 防路径穿越
    res.writeHead(403, { 'content-type': 'text/plain; charset=utf-8' });
    res.end('Forbidden');
    return;
  }
  const wantsHtml = (req.headers.accept || '').includes('text/html');
  if (!fs.existsSync(file) || fs.statSync(file).isDirectory()) {
    // SPA 兜底仅限 HTML 导航请求；JS/CSS 等资源 404，避免把 HTML 当 JS 返回触发 MIME 错误
    if (!wantsHtml || pathname.includes('.')) {
      res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' });
      res.end('Not Found');
      return;
    }
    file = path.join(DIST, 'index.html');
  }
  if (!fs.existsSync(file)) {
    res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' });
    res.end('frontend/dist 不存在：先执行 bash scripts/host_dev.sh frontend-gw');
    return;
  }
  const ext = path.extname(file).toLowerCase();
  res.writeHead(200, {
    'content-type': MIME[ext] || 'application/octet-stream',
    'cache-control': ext === '.html' ? 'no-store' : 'public, max-age=3600',
  });
  if (req.method === 'HEAD') { res.end(); return; }
  fs.createReadStream(file).pipe(res);
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`[gw-frontend] http://127.0.0.1:${PORT}/  (dist + /api -> ${API_HOST}:${API_PORT})`);
});
