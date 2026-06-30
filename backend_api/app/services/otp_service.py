"""Redis-backed OTP management for password reset."""
import logging
import random
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

import redis as _redis

from app.core.config import settings

logger = logging.getLogger(__name__)

OTP_TTL_SECONDS = 600       # 10 phút
OTP_MAX_ATTEMPTS = 5        # tối đa 5 lần nhập sai
_KEY_OTP      = "otp_reset:{}"
_KEY_ATTEMPTS = "otp_attempts:{}"

# ── Redis client (lazy singleton) ─────────────────────────────────────────────

_redis_client: Optional[_redis.Redis] = None


def _get_redis() -> Optional[_redis.Redis]:
    global _redis_client
    if _redis_client is None:
        try:
            _redis_client = _redis.from_url(settings.redis_url, decode_responses=True)
            _redis_client.ping()
        except Exception as exc:
            logger.error("Cannot connect to Redis: %s", exc)
            _redis_client = None
    return _redis_client


# ── OTP generation & verification ─────────────────────────────────────────────

def create_otp(user_id: int) -> str:
    """Tạo OTP 6 chữ số, lưu vào Redis với TTL 10 phút. Trả về mã OTP."""
    otp = f"{random.SystemRandom().randint(0, 999_999):06d}"
    r = _get_redis()
    if r is None:
        raise RuntimeError("Redis không khả dụng, không thể tạo OTP")
    r.setex(_KEY_OTP.format(user_id),      OTP_TTL_SECONDS, otp)
    r.setex(_KEY_ATTEMPTS.format(user_id), OTP_TTL_SECONDS, "0")
    return otp


def verify_otp(user_id: int, otp: str) -> bool:
    """Kiểm tra OTP. Trả về True nếu đúng; False nếu sai hoặc hết hạn.
    Xóa OTP sau khi xác thực thành công."""
    r = _get_redis()
    if r is None:
        return False

    attempts_key = _KEY_ATTEMPTS.format(user_id)
    otp_key      = _KEY_OTP.format(user_id)

    attempts = int(r.get(attempts_key) or 0)
    if attempts >= OTP_MAX_ATTEMPTS:
        return False

    stored = r.get(otp_key)
    if stored is None:
        return False

    if stored != otp.strip():
        r.incr(attempts_key)
        return False

    r.delete(otp_key, attempts_key)
    return True


def delete_otp(user_id: int) -> None:
    r = _get_redis()
    if r:
        r.delete(_KEY_OTP.format(user_id), _KEY_ATTEMPTS.format(user_id))


# ── Email sending ─────────────────────────────────────────────────────────────

def send_otp_email(to_email: str, username: str, otp: str) -> bool:
    """Gửi email chứa mã OTP đặt lại mật khẩu. Trả về True nếu thành công."""
    if not settings.smtp_sender_email or not settings.smtp_sender_password:
        logger.warning("SMTP chưa cấu hình — OTP %s (không gửi email)", otp)
        return False

    subject = "Mã xác nhận đặt lại mật khẩu — Hệ thống PCCC rừng Thanh Hóa"
    body = f"""
<div style="font-family:sans-serif;max-width:480px;margin:auto">
  <h2 style="color:#1565c0">Đặt lại mật khẩu</h2>
  <p>Xin chào <b>{username}</b>,</p>
  <p>Bạn (hoặc ai đó) đã yêu cầu đặt lại mật khẩu cho tài khoản này.</p>
  <div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:24px;text-align:center;margin:20px 0">
    <p style="margin:0 0 8px;color:#64748b;font-size:13px">Mã xác nhận (OTP)</p>
    <p style="margin:0;font-size:36px;font-weight:700;letter-spacing:8px;color:#1565c0">{otp}</p>
    <p style="margin:8px 0 0;color:#94a3b8;font-size:12px">Hiệu lực trong 10 phút</p>
  </div>
  <p>Nếu bạn không yêu cầu, hãy bỏ qua email này. Mật khẩu sẽ <b>không thay đổi</b>.</p>
  <hr style="border:none;border-top:1px solid #e2e8f0;margin:24px 0">
  <p style="color:#94a3b8;font-size:11px">
    Email tự động từ Hệ thống Phòng cháy chữa cháy rừng tỉnh Thanh Hóa — ESTEC
  </p>
</div>
"""
    try:
        msg = MIMEMultipart("alternative")
        msg["From"]    = settings.smtp_sender_email
        msg["To"]      = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "html"))

        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            server.starttls()
            server.login(settings.smtp_sender_email, settings.smtp_sender_password)
            server.send_message(msg)

        logger.info("OTP email sent to %s", to_email)
        return True
    except Exception as exc:
        logger.error("Failed to send OTP email: %s", exc)
        return False
