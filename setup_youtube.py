"""
TelePoster Pro - YouTube Kanalini Ulash Yo'riqnomasi va Sozlovchi Skript
Kinogolduz (@kino_goldiz) kanalini botga bir martalik ulash
"""
import os
import sys
import json
import webbrowser
from pathlib import Path

# Path sozlamalari
BASE_DIR = Path(__file__).resolve().parent
STORAGE_DIR = BASE_DIR / "storage"
CREDENTIALS_FILE = STORAGE_DIR / "client_secrets.json"
TOKEN_FILE = STORAGE_DIR / "youtube_token.json"

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly"
]


def setup_youtube():
    print("=" * 65)
    print("  🔴 YOUTUBE KANALNI BOTGA ULASH (Kinogolduz - @kino_goldiz)")
    print("=" * 65)
    print()

    # 1. Agar allaqachon ulangan bo'lsa
    if TOKEN_FILE.exists():
        print("✅ YouTube allaqachon ulangan!")
        print(f"Token fayli mavjud: {TOKEN_FILE}")
        try:
            from core.youtube_client import youtube_manager
            ok, info = youtube_manager._sync_get_channel_info()
            if ok:
                print(f"Kanal: {info.get('title')} ({info.get('custom_url')})")
                print(f"Obunachilar: {info.get('subscribers')} ta | Videolar: {info.get('video_count')} ta")
                return
        except Exception as e:
            print(f"Kanalni tekshirishda xatolik: {e}")

    # 2. Agar client_secrets.json bo'lmasa, qo'lda kiritish yoki fayl so'rash
    if not CREDENTIALS_FILE.exists():
        print("Google Cloud'dan OAuth ma'lumotlari kerak.")
        print("1. Google Cloud sahifasini ochish uchun Enter bosing...")
        try:
            input()
            webbrowser.open("https://console.cloud.google.com/apis/credentials")
        except Exception:
            pass

        print()
        print("Sizda 2 ta juda oson tanlov bor:")
        print("A) Yuklab olingan JSON faylni 'storage/client_secrets.json' deb saqlash")
        print("B) Yoki ekrandagi Client ID va Client Secret ni shu yerga ko'chirib yozish")
        print()
        choice = input("Tanlovingiz (A yoki B): ").strip().upper()

        if choice == "B":
            client_id = input("Client ID ni kiriting: ").strip()
            client_secret = input("Client Secret ni kiriting: ").strip()
            if not client_id or not client_secret:
                print("❌ Client ID yoki Secret bo'sh bo'lishi mumkin emas!")
                return

            creds_data = {
                "installed": {
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": ["http://localhost:8088/"]
                }
            }
            STORAGE_DIR.mkdir(parents=True, exist_ok=True)
            with open(CREDENTIALS_FILE, "w", encoding="utf-8") as f:
                json.dump(creds_data, f, indent=2)
            print("✅ client_secrets.json muvaffaqiyatli yaratildi!")
        else:
            print()
            print(f"Iltimos, yuklab olingan JSON faylni ushbu manzilga joylashtiring:")
            print(f"👉 {CREDENTIALS_FILE}")
            input("Faylni tashlaganingizdan keyin Enter bosing...")
            if not CREDENTIALS_FILE.exists():
                print(f"❌ Fayl topilmadi: {CREDENTIALS_FILE}")
                return

    # 3. Google OAuth Flow ni ishga tushirish
    print()
    print("🚀 Brauzeringizda Google tasdiqlash sahifasi ochilmoqda...")
    print("Iltimos, rasmda ko'rsatgan 'Kinogolduz' (@kino_goldiz) kanalingizni tanlang")
    print("va 'Разрешить / Allow' (Ruxsat berish) tugmasini bosing.")
    print()

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
        creds = flow.run_local_server(port=8088, prompt="consent", access_type="offline")

        with open(TOKEN_FILE, "w", encoding="utf-8") as token:
            token.write(creds.to_json())

        print("=" * 65)
        print("🎉 TABRIKLAYMIZ! YOUTUBE KANALINGIZ MUVAFFAQIYATLI ULANDI!")
        print(f"Doimiy token saqlandi: {TOKEN_FILE}")

        from core.youtube_client import youtube_manager
        ok, info = youtube_manager._sync_get_channel_info()
        if ok:
            print(f"Ulangan kanal: {info.get('title')} ({info.get('custom_url')})")
            print(f"Obunachilar: {info.get('subscribers')} ta | Videolar: {info.get('video_count')} ta")
        print("=" * 65)

    except Exception as e:
        print(f"❌ Ulanish jarayonida xatolik yuz berdi: {e}")


if __name__ == "__main__":
    setup_youtube()
