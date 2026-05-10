from __future__ import annotations

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

from app.config import UPLOAD_DIR


def save_upload(file: UploadFile) -> str:
    suffix = Path(file.filename or "").suffix or ".jpg"
    day_dir = UPLOAD_DIR / datetime.utcnow().strftime("%Y%m%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid4().hex}{suffix}"
    target = day_dir / filename
    content = file.file.read()
    target.write_bytes(content)
    return str(target.relative_to(UPLOAD_DIR.parent)).replace("\\", "/")
