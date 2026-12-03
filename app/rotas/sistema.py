"""GET /health."""

from fastapi import APIRouter

router = APIRouter()


@router.get("/health", tags=["Sistema"])
def health():
    """Verifica se a API Rumen está funcionando."""
    return {"status": "ok", "projeto": "Rumen", "version": "2.0.0"}
