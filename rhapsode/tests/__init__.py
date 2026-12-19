"""Tests never reach a real KoboldCPP. A generation cancels running memory work by
posting an abort (main._yield_memory_jobs); KoboldCPP may well be running on this
machine, so the abort is a no-op for every test. A test that checks it patches it."""
from services.kobold import KoboldClient


async def _no_abort(self, genkey):
    return None


KoboldClient._real_abort = getattr(KoboldClient, "_real_abort", KoboldClient.abort)
KoboldClient.abort = _no_abort
