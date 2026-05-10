from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Snapshot


router = APIRouter(prefix="/api/snapshots", tags=["snapshots"])


@router.get("")
def list_snapshots(db: Session = Depends(get_db), limit: int = 100):
    return db.query(Snapshot).order_by(Snapshot.captured_at.desc()).limit(limit).all()


@router.delete("/{snapshot_id}")
def delete_snapshot(snapshot_id: int, db: Session = Depends(get_db)):
    snapshot = db.query(Snapshot).filter(Snapshot.id == snapshot_id).first()
    if not snapshot:
        raise HTTPException(status_code=404, detail="snapshot not found")

    db.delete(snapshot)
    db.commit()
    return {"ok": True, "snapshot_id": snapshot_id}
