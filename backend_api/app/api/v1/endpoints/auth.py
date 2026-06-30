from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.security import hash_password, verify_password
from app.db.database import get_db_session
from app.db.models import User
from app.middleware.auth import get_current_user
from app.schemas.token_schema import ForgotPasswordRequest, LoginRequest, LoginResponse, ResetPasswordRequest
from app.schemas.user_schema import ChangePasswordRequest
from app.services.audit_service import log_action
from app.services.auth_service import login
from app.services.otp_service import create_otp, send_otp_email, verify_otp

router = APIRouter(prefix="/auth", tags=["authentication"])


@router.post("/login", response_model=LoginResponse)
def login_endpoint(payload: LoginRequest, request: Request, db: Session = Depends(get_db_session)):
    """Đăng nhập và nhận JWT access token."""
    ip_address = request.client.host if request.client else None
    return login(db, payload.username, payload.password, ip_address)


@router.post("/forgot-password", status_code=204)
def forgot_password_endpoint(payload: ForgotPasswordRequest, db: Session = Depends(get_db_session)):
    """Bước 1: Gửi OTP đặt lại mật khẩu đến email của user."""
    identity = payload.username_or_email.strip()
    user = (
        db.query(User).filter(User.username == identity, User.is_active.is_(True)).first()
        or db.query(User).filter(User.email == identity, User.is_active.is_(True)).first()
    )
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài khoản")
    if not user.email:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tài khoản này chưa có email")

    try:
        otp = create_otp(user.id)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc

    send_otp_email(user.email, user.username, otp)
    log_action(db, action="forgot_password", user_id=user.id, resource=f"user:{user.id}")


@router.post("/reset-password", status_code=204)
def reset_password_endpoint(payload: ResetPasswordRequest, db: Session = Depends(get_db_session)):
    """Bước 2: Xác nhận OTP và đặt lại mật khẩu."""
    identity = payload.username_or_email.strip()
    user = (
        db.query(User).filter(User.username == identity, User.is_active.is_(True)).first()
        or db.query(User).filter(User.email == identity, User.is_active.is_(True)).first()
    )
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài khoản")

    if not verify_otp(user.id, payload.otp):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Mã OTP không đúng hoặc đã hết hạn")

    if len(payload.new_password) < 8:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Mật khẩu mới phải có ít nhất 8 ký tự")

    user.hashed_password = hash_password(payload.new_password)
    db.commit()
    log_action(db, action="reset_password", user_id=user.id, resource=f"user:{user.id}")


@router.post("/change-password", status_code=204)
def change_password_endpoint(
    payload: ChangePasswordRequest,
    db: Session = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
):
    """Đổi mật khẩu (user tự đổi, cần cung cấp mật khẩu hiện tại)."""
    if not verify_password(payload.current_password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mật khẩu hiện tại không đúng",
        )
    if len(payload.new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Mật khẩu mới phải có ít nhất 8 ký tự",
        )
    current_user.hashed_password = hash_password(payload.new_password)
    db.commit()
    log_action(db, action="change_password", user_id=current_user.id, resource=f"user:{current_user.id}")
