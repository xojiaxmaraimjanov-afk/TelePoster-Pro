import sys
import os
import wsgiref.simple_server
import webbrowser
from pathlib import Path
from google_auth_oauthlib.flow import (
    InstalledAppFlow,
    _RedirectWSGIApp,
    _ExclusiveWSGIServer,
    _WSGIRequestHandler
)

sys.stdout.reconfigure(line_buffering=True)

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly"
]

CREDENTIALS_FILE = Path("storage/client_secrets.json")
TOKEN_FILE = Path("storage/youtube_token.json")
URL_FILE = Path("storage/oauth_url.txt")

def main():
    print("OAUTH JARAYONI BOSHLANDI...", flush=True)
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
    
    port = 8088
    wsgi_app = _RedirectWSGIApp("Kinogolduz kanali muvaffaqiyatli ulandi! Endi ushbu brauzer oynasini yopishingiz mumkin.")
    local_server = wsgiref.simple_server.make_server(
        "localhost",
        port,
        wsgi_app,
        server_class=_ExclusiveWSGIServer,
        handler_class=_WSGIRequestHandler
    )

    try:
        flow.redirect_uri = f"http://localhost:{port}/"
        auth_url, _ = flow.authorization_url(prompt="consent", access_type="offline")

        # Havolani faylga yozamiz
        with open(URL_FILE, "w", encoding="utf-8") as f:
            f.write(auth_url)

        print(f"AUTH_URL_READY: {auth_url}", flush=True)

        # Brauzerda ochish
        webbrowser.open(auth_url, new=1, autoraise=True)

        print("Google tasdiq javobi kutilmoqda (brauzerdan ruxsat berish kutilmoqda)...", flush=True)
        local_server.handle_request()

        authorization_response = wsgi_app.last_request_uri.replace("http", "https")
        flow.fetch_token(authorization_response=authorization_response)

        with open(TOKEN_FILE, "w", encoding="utf-8") as token:
            token.write(flow.credentials.to_json())

        print("TOKEN_SAVED_SUCCESSFULLY", flush=True)

        from core.youtube_client import youtube_manager
        ok, info = youtube_manager._sync_get_channel_info()
        if ok:
            print(f"ULANGAN KANAL: {info.get('title')} ({info.get('custom_url')})", flush=True)
            print(f"OBUNACHILAR: {info.get('subscribers')} ta", flush=True)
        else:
            print(f"Kanal xatosi: {info}", flush=True)

    finally:
        local_server.server_close()
        if URL_FILE.exists():
            URL_FILE.unlink(missing_ok=True)

if __name__ == "__main__":
    main()
