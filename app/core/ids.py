import uuid


def uid() -> str:
    """String UUID4 — matches the frontend's `id: string` across every model."""
    return str(uuid.uuid4())
