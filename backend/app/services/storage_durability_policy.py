"""Prevent new user files being stored on an unverified ephemeral production disk.

Existing documents and artifacts remain accessible. Remote artifact storage is a separately configured, default-off path.
A durable mount and independent restore rehearsal are required before live rollout.
"""
from app.config.settings import Settings, settings


def local_writes_permitted(cfg: Settings = settings) -> bool:
    return cfg.APP_ENV != "production" or cfg.LOCAL_UPLOAD_DURABLE_STORAGE_VERIFIED


def artifact_writes_permitted(cfg: Settings = settings) -> bool:
    # Explicit owner-approved testing may use disposable local artifact files.
    # Never mark the mount as durable or allow document uploads as a side effect.
    return cfg.ARTIFACT_REMOTE_STORAGE_ENABLED or local_writes_permitted(cfg) or (
        cfg.APP_ENV == "production"
        and cfg.EPHEMERAL_ARTIFACT_TEST_MODE_ENABLED
    )
