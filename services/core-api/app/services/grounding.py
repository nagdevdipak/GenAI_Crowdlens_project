import asyncio
import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from app.db import SessionLocal
from app.models import BaselineReport, CollectedItem, GroundingJob, Project
from app.services.citation_check import verify_report
from app.services.llm import record_cost
from adapters.bettafish import BettaFishAdapter

logger = logging.getLogger(__name__)


def upsert_items(session, job_id: uuid.UUID, items: List[Dict[str, Any]]) -> int:
    if not items:
        return 0

    inserted_count = 0
    for it in items:
        pub_at = None
        if it.get("published_at"):
            try:
                # Handle ISO timestamps ending in Z or with offsets
                ts_str = it["published_at"].replace("Z", "+00:00")
                pub_at = datetime.fromisoformat(ts_str)
            except Exception as e:
                logger.warning("Could not parse published_at '%s': %s", it.get("published_at"), e)

        stmt = (
            insert(CollectedItem)
            .values(
                item_id=it["item_id"],
                job_id=job_id,
                source=it["source"],
                url=it["url"],
                published_at=pub_at,
                text=it["text"],
                language=it.get("language"),
                metrics=it.get("metrics"),
                region=it.get("region"),
            )
            .on_conflict_do_nothing(index_elements=["item_id"])
        )
        res = session.execute(stmt)
        if res.rowcount > 0:
            inserted_count += 1

    session.commit()
    return inserted_count


async def run_grounding(
    job_id: uuid.UUID,
    adapter: BettaFishAdapter,
    poll_interval: float = 2.0,
    max_duration: float = 2700.0,
) -> None:
    logger.info("Starting background grounding poller for job %s", job_id)
    elapsed = 0.0

    try:
        while elapsed < max_duration:
            status_data = await adapter.get_status(str(job_id))
            job_status = status_data.get("status")
            progress = status_data.get("progress")

            with SessionLocal() as session:
                job = session.get(GroundingJob, job_id)
                if not job:
                    logger.error("Grounding job %s not found in DB during poll", job_id)
                    return

                job.progress = progress
                session.commit()

                if job_status == "done":
                    logger.info("Grounding job %s reported done. Fetching items...", job_id)
                    # Page items from adapter
                    offset = 0
                    limit = 100
                    total = 0

                    while True:
                        items_page = await adapter.get_items(str(job_id), offset=offset, limit=limit)
                        items = items_page.get("items", [])
                        total = items_page.get("total", len(items))

                        if items:
                            upsert_items(session, job_id, items)

                        offset += len(items)
                        if offset >= total or not items:
                            break

                    # Commit job status done and project status grounded
                    job.status = "done"
                    project = session.get(Project, job.project_id)
                    if project:
                        project.status = "grounded"
                    session.commit()
                    logger.info("Grounding job %s successfully completed and project set to grounded", job_id)
                    return

                elif job_status == "failed":
                    logger.warning("Grounding job %s reported failure by adapter", job_id)
                    job.status = "failed"
                    project = session.get(Project, job.project_id)
                    if project:
                        project.status = "failed"
                    session.commit()
                    return

            await asyncio.sleep(poll_interval)
            elapsed += poll_interval

        # Timeout reached
        logger.error("Grounding job %s timed out after %s seconds", job_id, max_duration)
        with SessionLocal() as session:
            job = session.get(GroundingJob, job_id)
            if job:
                job.status = "failed"
                project = session.get(Project, job.project_id)
                if project:
                    project.status = "failed"
                session.commit()

    except Exception as exc:
        logger.error("Unhandled error in run_grounding for job %s: %s", job_id, exc, exc_info=True)
        try:
            with SessionLocal() as session:
                job = session.get(GroundingJob, job_id)
                if job:
                    job.status = "failed"
                    project = session.get(Project, job.project_id)
                    if project:
                        project.status = "failed"
                    session.commit()
        except Exception as inner_exc:
            logger.critical("Failed to record failed status for job %s: %s", job_id, inner_exc)


async def run_analysis(
    job_id: uuid.UUID,
    report_id: uuid.UUID,
    adapter: BettaFishAdapter,
    poll_interval: float = 2.0,
    max_duration: float = 1800.0,
) -> None:
    """
    Background poller for baseline analysis: polls adapter GET /analyze/{report_id},
    stores summary on completion, runs citation verification, and records analysis cost
    if usage metadata is present.
    """
    logger.info("Starting background analysis poller for job %s report %s", job_id, report_id)
    elapsed = 0.0

    try:
        while elapsed < max_duration:
            analysis_data = await adapter.get_analysis(str(report_id))
            status_val = analysis_data.get("status")

            if status_val == "done":
                summary = analysis_data.get("summary")
                if summary is None:
                    summary = {}

                with SessionLocal() as session:
                    report = session.get(BaselineReport, report_id)
                    if report:
                        report.summary = summary
                        session.commit()

                    verified = verify_report(session, job_id, summary, report_id=report_id)

                    usage = analysis_data.get("usage")
                    if not usage and analysis_data.get("cost_usd") is not None:
                        usage = {"cost_usd": analysis_data.get("cost_usd")}
                    if usage:
                        job = session.get(GroundingJob, job_id)
                        if job:
                            record_cost(session, job.project_id, "analysis", "report-model", usage)

                logger.info(
                    "Analysis report %s completed (verified=%s)",
                    report_id,
                    verified,
                )
                return

            if status_val == "failed":
                err = analysis_data.get("error")
                if isinstance(err, dict):
                    err_msg = err.get("message") or str(err)
                else:
                    err_msg = str(err or "Adapter analysis failed")
                logger.warning("Analysis report %s failed: %s", report_id, err_msg)
                with SessionLocal() as session:
                    report = session.get(BaselineReport, report_id)
                    if report:
                        report.summary = {"_status": "failed", "error": err_msg}
                        report.verified = False
                        session.commit()
                return

            await asyncio.sleep(poll_interval)
            elapsed += poll_interval

        timeout_msg = f"Analysis report {report_id} timed out after {max_duration} seconds"
        logger.error(timeout_msg)
        with SessionLocal() as session:
            report = session.get(BaselineReport, report_id)
            if report:
                report.summary = {"_status": "failed", "error": timeout_msg}
                report.verified = False
                session.commit()

    except Exception as exc:
        logger.error("Unhandled error in run_analysis for report %s: %s", report_id, exc, exc_info=True)
        try:
            with SessionLocal() as session:
                report = session.get(BaselineReport, report_id)
                if report:
                    report.summary = {"_status": "failed", "error": str(exc)}
                    report.verified = False
                    session.commit()
        except Exception as inner_exc:
            logger.critical("Failed to record failed status for report %s: %s", report_id, inner_exc)
