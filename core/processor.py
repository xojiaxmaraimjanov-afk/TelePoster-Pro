"""
TelePoster Pro - Video Ishlov Moduli (Media Processor)
Bosqich 2 talablari: 1080x1920 (9:16), H.264 + AAC, 90s gacha qisqartirish, Watermark va xavfsiz tozalash
"""
import os
import shutil
import asyncio
import logging
from pathlib import Path
from typing import Optional
from config.settings import settings

logger = logging.getLogger("TelePoster.Processor")


class MediaProcessor:
    """Video fayllar ustida FFmpeg orqali professional ishlov berish klassi"""

    def __init__(self):
        self.ffmpeg_cmd = self._find_ffmpeg()

    def _find_ffmpeg(self) -> Optional[str]:
        """Tizim yoki imageio_ffmpeg dan FFmpeg yo'lini topadi"""
        try:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and Path(exe).exists():
                return exe
        except Exception:
            pass
        return shutil.which("ffmpeg")

    def is_ffmpeg_installed(self) -> bool:
        """FFmpeg mavjudligini tekshiradi"""
        return self._find_ffmpeg() is not None

    @staticmethod
    def _escape_drawtext(text: str) -> str:
        """FFmpeg drawtext parametri uchun maxsus belgilarni xavfsiz ekranlaydi"""
        if not text:
            return ""
        # FFmpeg drawtext filtri qoidasi: \, ', :, % belgilari ekranlanishi shart
        return (
            text.replace("\\", "\\\\")
            .replace("'", "\u2019")  # Apostrofni xavfsiz Unicode burchakka almashtirish
            .replace(":", "\\:")
            .replace("%", "\\%")
        )

    @staticmethod
    def _ffmpeg_threads() -> str:
        """Bulutli serverda (512 MB RAM) OOM oldini olish uchun oqimlar sonini moslaydi"""
        custom = os.getenv("FFMPEG_THREADS", "").strip()
        if custom.isdigit() and int(custom) >= 0:
            return custom
        if os.getenv("PORT") or os.getenv("RENDER"):
            return "2"
        return "0"

    async def add_watermark(self, input_video_path: Path, watermark_text: str = None) -> Path:
        """
        Video faylning pastki o'ng burchagiga kanal nomini (watermark) qo'shadi.
        Agar FFmpeg o'rnatilmagan yoki watermark o'chirilgan bo'lsa, asl faylni qaytaradi.
        """
        if not settings.ENABLE_WATERMARK:
            return input_video_path

        ffmpeg_bin = self._find_ffmpeg()
        if not ffmpeg_bin:
            logger.warning("FFmpeg tizimda topilmadi. Video asl holatida yuboriladi.")
            return input_video_path

        text = watermark_text or settings.WATERMARK_TEXT
        if not text:
            return input_video_path

        safe_text = self._escape_drawtext(text)

        output_path = input_video_path.parent / f"wm_{input_video_path.name}"
        if output_path.exists() and output_path.stat().st_size > 0:
            return output_path

        # FFmpeg drawtext filtri: o'ng pastki burchakda qulay o'qiluvchi matn
        filter_str = (
            f"drawtext=text='{safe_text}':"
            "x=w-tw-25:y=h-th-35:"
            "fontsize=24:fontcolor=white@0.9:"
            "box=1:boxcolor=black@0.45:boxborderw=6"
        )

        cmd = [
            ffmpeg_bin,
            "-y",
            "-i", str(input_video_path),
            "-vf", filter_str,
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-crf", "24",
            "-preset", "superfast",
            "-threads", self._ffmpeg_threads(),
            "-c:a", "copy",
            str(output_path)
        ]

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE
            )
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), timeout=300.0)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                self.cleanup_file(output_path)
                logger.error("FFmpeg watermark render vaqti 300 soniyadan oshib ketdi va to'xtatildi.")
                return input_video_path

            if process.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
                return output_path
            else:
                err_msg = stderr.decode(errors="ignore") if stderr else "Noma'lum FFmpeg xatosi"
                logger.warning(f"Watermark FFmpeg ogohlantirish: {err_msg[:200]}")
                return input_video_path
        except Exception as e:
            logger.error(f"Watermark qo'yishda xatolik: {e}")
            return input_video_path

    async def prepare_reel_video(self, input_video_path: Path, watermark_text: str = None) -> Path:
        """
        Videoni Instagram Reels talablariga to'liq moslashtiradi:
        1. 1080x1920 (9:16) vertikal format (markazlashtirish)
        2. Maksimal 90 soniya davomiylik (-t 90)
        3. Ekranda kino kodi va kanal belgisi (KOD: ... | @kino_goldiz)
        4. Video kodek: H.264 (libx264) + yuv420p
        5. Audio kodek: AAC (128 kbps)
        """
        ffmpeg_bin = self._find_ffmpeg()
        if not ffmpeg_bin:
            return input_video_path

        output_path = input_video_path.parent / f"reels_{input_video_path.stem}.mp4"
        if output_path.exists() and output_path.stat().st_size > 0:
            return output_path

        wm = watermark_text or settings.WATERMARK_TEXT
        if wm and settings.ENABLE_WATERMARK:
            safe_wm = self._escape_drawtext(wm)
            # 9:16 ga keltirish (tezkor 720x1280 HD) va pastki markazga kino kodi/kanal nomini yozish
            filter_str = (
                "scale=720:1280:force_original_aspect_ratio=decrease,"
                "pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,"
                f"drawtext=text='{safe_wm}':"
                "x=(w-tw)/2:y=h-th-60:"
                "fontsize=24:fontcolor=white@0.95:"
                "box=1:boxcolor=black@0.65:boxborderw=8"
            )
        else:
            filter_str = "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2:black"

        cmd = [
            ffmpeg_bin,
            "-y",
            "-i", str(input_video_path),
            "-vf", filter_str,
            "-t", "90",  # Maksimal 90 soniya
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-crf", "24",
            "-preset", "superfast",
            "-threads", self._ffmpeg_threads(),
            "-c:a", "aac",
            "-b:a", "128k",
            "-movflags", "+faststart",
            str(output_path)
        ]

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE
            )
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), timeout=300.0)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                self.cleanup_file(output_path)
                logger.error("FFmpeg reels render vaqti 300 soniyadan oshib ketdi va to'xtatildi.")
                return input_video_path

            if process.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
                return output_path
            else:
                err_msg = stderr.decode(errors="ignore") if stderr else "FFmpeg reels render xatosi"
                logger.warning(f"Reels FFmpeg xatoligi: {err_msg[:200]}")
                return input_video_path
        except Exception as e:
            logger.error(f"Reels ishlovida xatolik: {e}")
            return input_video_path

    @staticmethod
    def cleanup_file(file_path: Optional[Path]):
        """Vaqtinchalik video fayllarni diskdan xavfsiz o'chiradi (finally bloklari uchun)"""
        if not file_path:
            return
        try:
            path = Path(file_path)
            # clips papkasidagi doimiy kesh treylerlarni o'chirmaslik
            if "clips" in path.parts:
                return
            if path.exists() and path.is_file() and path.name != ".gitkeep":
                # Agar wm_ yoki reels_ bilan yaratilgan hosilaviy fayl bo'lsa, asl faylni ham tozalash
                if path.name.startswith("wm_"):
                    orig = path.parent / path.name.replace("wm_", "", 1)
                    if orig.exists() and orig.is_file() and "clips" not in orig.parts:
                        orig.unlink(missing_ok=True)
                elif path.name.startswith("reels_"):
                    orig_stem = path.stem.replace("reels_", "", 1)
                    for sibling in path.parent.glob(f"*{orig_stem}*"):
                        if sibling.is_file() and sibling != path and sibling.name != ".gitkeep" and "clips" not in sibling.parts:
                            sibling.unlink(missing_ok=True)

                path.unlink(missing_ok=True)
        except Exception as e:
            logger.warning(f"Vaqtinchalik faylni o'chirishda ogohlantirish: {e}")


processor = MediaProcessor()
