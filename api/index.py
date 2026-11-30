from http.server import BaseHTTPRequestHandler

HTML_CONTENT = """<!DOCTYPE html>
<html lang="uz">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>TelePoster Pro - Cloud Dashboard</title>
    <style>
        * { margin: 0; padding: 0; box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }
        body { background: #0f172a; color: #f8fafc; min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 20px; }
        .card { background: #1e293b; border: 1px solid #334155; border-radius: 16px; padding: 32px; max-width: 600px; width: 100%; box-shadow: 0 10px 25px rgba(0,0,0,0.5); text-align: center; }
        .badge { display: inline-block; background: #059669; color: #fff; font-size: 13px; font-weight: 600; padding: 6px 14px; border-radius: 9999px; margin-bottom: 20px; letter-spacing: 0.5px; }
        h1 { font-size: 28px; font-weight: 800; margin-bottom: 12px; background: linear-gradient(135deg, #38bdf8, #818cf8); -webkit-background-clip: text; -webkit-text-fill-color: transparent; }
        p { color: #94a3b8; font-size: 15px; line-height: 1.6; margin-bottom: 24px; }
        .stats-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 16px; margin-bottom: 28px; text-align: left; }
        .stat-item { background: #0f172a; padding: 16px; border-radius: 12px; border: 1px solid #334155; }
        .stat-label { font-size: 12px; color: #64748b; text-transform: uppercase; margin-bottom: 4px; font-weight: 600; }
        .stat-value { font-size: 16px; color: #f1f5f9; font-weight: 700; }
        .btn-group { display: flex; gap: 12px; justify-content: center; }
        .btn { display: inline-flex; align-items: center; justify-content: center; padding: 12px 24px; font-size: 14px; font-weight: 600; text-decoration: none; border-radius: 10px; transition: 0.2s; }
        .btn-primary { background: #2563eb; color: white; }
        .btn-primary:hover { background: #1d4ed8; }
        .btn-secondary { background: #334155; color: #cbd5e1; }
        .btn-secondary:hover { background: #475569; }
        footer { margin-top: 24px; font-size: 12px; color: #64748b; }
    </style>
</head>
<body>
    <div class="card">
        <div class="badge">● TIZIM ONLAYN</div>
        <h1>TelePoster Pro</h1>
        <p>Telegram, Instagram Reels va YouTube Shorts uchun avtomatlashtirilgan sun'iy intellekt (AI) cross-posting tizimi.</p>
        
        <div class="stats-grid">
            <div class="stat-item">
                <div class="stat-label">Asosiy Kanal</div>
                <div class="stat-value">@kino_goldiz</div>
            </div>
            <div class="stat-item">
                <div class="stat-label">Telegram Bot</div>
                <div class="stat-value">@TelePoster_Pro_bot</div>
            </div>
            <div class="stat-item">
                <div class="stat-label">AI Dvigatel</div>
                <div class="stat-value">Google Gemini Vision</div>
            </div>
            <div class="stat-item">
                <div class="stat-label">Ishlash Rejimi</div>
                <div class="stat-value">Cross-Platform 24/7</div>
            </div>
        </div>

        <div class="btn-group">
            <a href="https://t.me/TelePoster_Pro_bot" target="_blank" class="btn btn-primary">🤖 Botni Ochish</a>
            <a href="https://t.me/kino_goldiz" target="_blank" class="btn btn-secondary">📢 Kanalga O'tish</a>
        </div>
    </div>
    <footer>TelePoster Pro &bull; Cloud Dashboard &bull; Version 1.1.0</footer>
</body>
</html>
"""

class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(HTML_CONTENT.encode('utf-8'))
