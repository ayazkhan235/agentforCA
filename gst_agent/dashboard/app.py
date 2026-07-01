"""Minimal local dashboard for the CA to review and approve filings.

Served on localhost only. Routes:
  GET  /                     — job queue
  GET  /jobs/{job_id}        — job detail (invoices, exceptions, staged draft)
  POST /jobs/{job_id}/approve — file the return (guarded by the orchestrator)
  GET  /quarantine           — unmatched emails needing manual client assignment
  POST /quarantine/{msg_id}/assign — assign an email to a client

Kept to inline HTML to avoid a template-file dependency; swap in Jinja templates when
the UI grows.
"""

from __future__ import annotations

import html

from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, RedirectResponse

from ..db import Database
from ..models import JobStatus
from ..orchestrator import Orchestrator


def create_app(db: Database, orchestrator: Orchestrator) -> FastAPI:
    app = FastAPI(title="Virtual GST Executive")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        rows = []
        for job in db.list_jobs():
            approve = ""
            if job.status is JobStatus.AWAITING_APPROVAL and not job.blocking_issues:
                approve = (
                    f'<form method="post" action="/jobs/{job.id}/approve" '
                    f'style="display:inline">'
                    f'<button>Approve &amp; File</button></form>'
                )
            rows.append(
                f"<tr><td><a href='/jobs/{html.escape(job.id)}'>{html.escape(job.id)}</a></td>"
                f"<td>{html.escape(job.status.value)}</td>"
                f"<td>{len(job.issues)} ({len(job.blocking_issues)} blocking)</td>"
                f"<td>{approve}</td></tr>"
            )
        return _page(
            "GST Review Queue",
            f"<p><a href='/quarantine'>Unmatched emails →</a></p>"
            "<table><tr><th>Job</th><th>Status</th><th>Issues</th><th></th></tr>"
            + "".join(rows) + "</table>",
        )

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_detail(job_id: str) -> str:
        job = db.get_job(job_id)
        if job is None:
            return _page("Not found", f"<p>No job {html.escape(job_id)}</p>")
        issues = "".join(
            f"<li>[{i.severity.value}] {html.escape(i.message)}</li>" for i in job.issues
        ) or "<li>None</li>"
        n_inv = len(job.draft.invoices) if job.draft else 0
        ref = job.draft.gsp_reference if job.draft else None
        return _page(
            f"Job {html.escape(job_id)}",
            f"<p>Status: <b>{job.status.value}</b></p>"
            f"<p>Invoices staged: {n_inv}</p>"
            f"<p>GSP reference: {html.escape(ref or '—')}</p>"
            f"<h3>Exceptions</h3><ul>{issues}</ul>"
            f"<p><a href='/'>← back</a></p>",
        )

    @app.post("/jobs/{job_id}/approve")
    def approve(job_id: str):
        orchestrator.approve_and_file(job_id)
        return RedirectResponse(url=f"/jobs/{job_id}", status_code=303)

    @app.get("/quarantine", response_class=HTMLResponse)
    def quarantine() -> str:
        clients = db.list_clients()
        opts = "".join(
            f"<option value='{html.escape(c.code)}'>{html.escape(c.code)} — {html.escape(c.name)}</option>"
            for c in clients
        )
        rows = []
        for q in db.list_quarantine():
            rows.append(
                f"<tr><td>{html.escape(q['sender'])}</td>"
                f"<td>{html.escape(q['subject'])}</td>"
                f"<td>{html.escape(q['reason'])}</td>"
                f"<td><form method='post' action='/quarantine/{html.escape(q['message_id'])}/assign'>"
                f"<select name='client_code'>{opts}</select> "
                f"<button>Assign</button></form></td></tr>"
            )
        body = (
            "<table><tr><th>From</th><th>Subject</th><th>Reason</th><th>Assign</th></tr>"
            + ("".join(rows) or "<tr><td colspan=4>Nothing to review 🎉</td></tr>")
            + "</table><p><a href='/'>← back</a></p>"
        )
        return _page("Unmatched Emails", body)

    @app.post("/quarantine/{message_id}/assign")
    def assign(message_id: str, client_code: str = Form(...)):
        # Record the sender→client mapping so this sender auto-matches next time,
        # then clear it from the queue. (Re-running ingest will now file it.)
        for q in db.list_quarantine(include_resolved=True):
            if q["message_id"] == message_id:
                db.remember_sender(q["sender"], client_code)
                break
        db.resolve_quarantine(message_id)
        return RedirectResponse(url="/quarantine", status_code=303)

    return app


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:2rem;max-width:60rem}"
        "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;"
        "padding:.4rem .6rem;text-align:left}button{cursor:pointer}</style></head>"
        f"<body><h1>{html.escape(title)}</h1>{body}</body></html>"
    )
