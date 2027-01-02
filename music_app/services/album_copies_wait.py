"""A matching job whose album's copies are being told apart again waits for that, a few minutes at a time.

Which files are copies of one album is stored (``library.album_duplicate_results``) and brought up to date by the
Problematic Files pass. A job that reads an album before the pass has seen its change asks for the pass
(``mark_copies``), is put back (``wait_for_copies``) and no attempt is counted: it is neither a failure nor a
provider's outage."""
from __future__ import annotations

from datetime import datetime, timedelta

ASK_AGAIN_IN = timedelta(minutes=2)


class CopiesOutOfDate(Exception):
    """An album of the job has a change the stored duplicate results do not hold yet."""


def wait_for_copies(repository, *, job_id: int, worker_id: str, observed_at: datetime) -> dict[str, object]:
    repository.finish(job_id=job_id, worker_id=worker_id, state="retry_wait", classification="copies_out_of_date",
                      observed_at=observed_at, retry_at=observed_at + ASK_AGAIN_IN, attempted=False)
    return {"processed": True, "state": "retry_wait", "classification": "copies_out_of_date", "job_id": job_id}
