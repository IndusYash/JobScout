"""Independent URL, HTTP status, closed-marker, and deadline verification."""

from datetime import datetime, timezone

import httpx

from applications.jobscout.models import VerificationResult, VerificationStatus

_CLOSED_MARKERS = (
    "no longer accepting applications",
    "this job has expired",
    "position has been filled",
    "this position is closed",
    "job not found",
    "posting has closed",
)


class OpportunityVerifier:
    """Verifies whether a discovered opportunity URL is still live and open."""

    async def verify(
        self,
        url: str,
        *,
        deadline_at: datetime | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> VerificationResult:
        """Check deadline and HTTP liveness without fabricating open status."""
        now = datetime.now(timezone.utc)
        if deadline_at is not None:
            dl = deadline_at if deadline_at.tzinfo else deadline_at.replace(tzinfo=timezone.utc)
            if dl < now:
                return VerificationResult(
                    status=VerificationStatus.EXPIRED,
                    reason=f"Application deadline passed ({dl.isoformat()}).",
                )

        headers = {"User-Agent": "JobScout/0.1 (public-career-verifier)"}
        try:
            if client is not None:
                resp = await client.get(url, headers=headers, timeout=15.0, follow_redirects=True)
            else:
                async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as own:
                    resp = await own.get(url, headers=headers)
        except httpx.HTTPError as exc:
            return VerificationResult(
                status=VerificationStatus.UNVERIFIED,
                reason=f"Network error during verification: {exc}",
            )

        if resp.status_code in (404, 410):
            return VerificationResult(
                status=VerificationStatus.CLOSED,
                http_status=resp.status_code,
                final_url=str(resp.url),
                reason=f"Application page returned HTTP {resp.status_code}.",
            )
        if resp.status_code >= 400:
            return VerificationResult(
                status=VerificationStatus.UNVERIFIED,
                http_status=resp.status_code,
                final_url=str(resp.url),
                reason=f"Could not verify due to HTTP {resp.status_code}.",
            )

        body_lower = resp.text.lower()
        for marker in _CLOSED_MARKERS:
            if marker in body_lower:
                return VerificationResult(
                    status=VerificationStatus.CLOSED,
                    http_status=resp.status_code,
                    final_url=str(resp.url),
                    reason=f"Page indicates vacancy is closed ('{marker}').",
                )

        return VerificationResult(
            status=VerificationStatus.VERIFIED_OPEN,
            http_status=resp.status_code,
            final_url=str(resp.url),
            reason="Application page is live and no closed markers were detected.",
        )
