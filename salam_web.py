"""Salam Bot - PC sürümü. Çalıştır: python salam_web.py  (tarayıcı kendiliğinden açılır)
Gerekenler: salam_core.py (aynı klasörde), requests, certifi (isteğe bağlı)."""
import json
import os
import sys
import threading
import time
from collections import defaultdict, deque
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from salam_core import SalamBotLogic, APP_VERSION

BOT = SalamBotLogic()
# Sunucuda (Render vb.) PORT ortam değişkeni verilir; bilgisayarında 8765 kullanılır.
ONLINE = 'PORT' in os.environ
PORT = int(os.environ.get('PORT', 8765))
HOST = '0.0.0.0' if ONLINE else '127.0.0.1'

# Basit kötüye kullanım koruması: IP başına dakikada 15 mesaj, mesaj başına 500 karakter.
HITS = defaultdict(deque)


def rate_limited(ip, limit=15, window=60):
    now = time.time()
    q = HITS[ip]
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return True
    q.append(now)
    return False

PAGE = """<!doctype html>
<html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Salam Bot</title>
<meta name="description" content="Salam Bot, merak ettiklerinizi hızlıca bulmanız için tasarlanmış bir soru botudur: hava durumu, döviz, çeviri, hesaplama, resim çizme ve genel bilgi.">
<style>
  :root { color-scheme: dark; --bg:#12141c; --bot:#2e3847; --me:#2680e6; --accent:#66ccff; }
  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; }
  body { background: var(--bg); color: #fff; font: 15px/1.45 system-ui, sans-serif;
         display: flex; flex-direction: column; max-width: 820px; margin: 0 auto; padding: 12px; }
  h1 { font-size: 18px; text-align: center; color: var(--accent); margin: 6px 0 12px; }
  #chat { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding-bottom: 8px; }
  .msg { max-width: 75%; padding: 10px 12px; border-radius: 12px; white-space: pre-wrap; overflow-wrap: anywhere; }
  .me { align-self: flex-end; background: var(--me); }
  .bot { align-self: flex-start; background: var(--bot); }
  .msg img { display: block; max-width: 100%; margin-top: 8px; border-radius: 8px; }
  form { display: flex; gap: 8px; margin-top: 8px; }
  input { flex: 1; padding: 14px 12px; border: 0; border-radius: 10px; background: var(--bot); color: #fff; font: inherit; }
  button { padding: 0 22px; border: 0; border-radius: 10px; background: var(--me); color: #fff; font: inherit; font-weight: 600; cursor: pointer; }
  button:disabled { opacity: .5; cursor: default; }
</style></head>
<body>
<h1>Salam Bot v__VERSION__</h1>
<div id="chat"></div>
<form id="f"><input id="q" autocomplete="off" autofocus placeholder="Soru sorun veya resim çizdirin..."><button id="b">Gönder</button></form>
<script>
const chat = document.getElementById('chat'), q = document.getElementById('q'), b = document.getElementById('b');
function add(text, cls, img) {
  const d = document.createElement('div'); d.className = 'msg ' + cls; d.textContent = text;
  if (img) { const i = document.createElement('img'); i.src = img; i.alt = 'Üretilen görsel'; d.appendChild(i); }
  chat.appendChild(d); chat.scrollTop = chat.scrollHeight; return d;
}
add('Merhaba! Ben Salam Bot v__VERSION__.', 'bot');
document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const text = q.value.trim(); if (!text) return;
  q.value = ''; add(text, 'me'); b.disabled = true;
  const wait = add('Yanıt hazırlanıyor...', 'bot');
  try {
    const r = await fetch('/api', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text}) });
    const data = await r.json();
    wait.remove(); add(data.text, 'bot', data.image_url);
  } catch (err) {
    wait.remove(); add('Sunucuya ulaşamadım. salam_web.py hâlâ çalışıyor mu?', 'bot');
  }
  b.disabled = false; q.focus();
});
</script></body></html>
""".replace('__VERSION__', APP_VERSION)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ('/', '/index.html'):
            self._send(200, PAGE.encode('utf-8'), 'text/html; charset=utf-8')
        elif self.path == '/googlebd85e4f299808cfa.html':
            self._send(200, b'google-site-verification: googlebd85e4f299808cfa.html',
                       'text/html; charset=utf-8')
        else:
            self._send(404, b'Not found', 'text/plain')

    def do_POST(self):
        if self.path != '/api':
            return self._send(404, b'Not found', 'text/plain')
        try:
            length = int(self.headers.get('Content-Length', 0))
            text = json.loads(self.rfile.read(length) or b'{}').get('text', '').strip()[:500]
            ip = (self.headers.get('X-Forwarded-For') or self.client_address[0]).split(',')[0].strip()
            if not text:
                res = {'text': 'Bir şey yazmadın gibi görünüyor.', 'image_url': None}
            elif rate_limited(ip):
                res = {'text': 'Çok hızlı mesaj gönderiyorsun, bir dakika bekleyip tekrar dene.', 'image_url': None}
            else:
                res = BOT.process(text)
        except Exception:
            res = {'text': 'Bir hata oluştu, tekrar dener misin?', 'image_url': None}
        self._send(200, json.dumps(res, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')

    def log_message(self, *args):  # konsolu sessiz tut
        pass


if __name__ == '__main__':
    server = ThreadingHTTPServer((HOST, PORT), Handler)  # yerelde sadece bu bilgisayardan erişilir
    url = f'http://127.0.0.1:{PORT}'
    print(f'Salam Bot çalışıyor: {url}   (kapatmak için Ctrl+C)')
    if not ONLINE and '--no-browser' not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
