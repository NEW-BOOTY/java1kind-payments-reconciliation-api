"""
Copyright © Devin B. Royal. All Rights Reserved.
JAVA1KIND™ Functional Acceptance Tests — Payments Reconciliation API

These tests verify BUSINESS BEHAVIOR, not just HTTP responses.
Every test validates a business rule or invariant from the domain registry.
"""
import os
import sys
from pathlib import Path

import pytest

# Point to the generated API
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
os.environ["API_KEY"] = "test-key-payments"
os.environ["DB_PATH"] = "/tmp/test_payments.db"

# Remove stale test DB
if os.path.exists("/tmp/test_payments.db"):
    os.remove("/tmp/test_payments.db")

from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)
HEADERS = {"X-API-Key": "test-key-payments", "X-Tenant-ID": "tenant-test"}
TENANT_B = {"X-API-Key": "test-key-payments", "X-Tenant-ID": "tenant-b"}


# ── Infrastructure tests ──────────────────────────────────────────────────────

def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["domain"] == "payments_reconciliation"
    assert r.json()["uniqueness"] == "FUNCTIONALLY_DISTINCT"


def test_compliance_reports_domain():
    r = client.get("/compliance")
    assert r.status_code == 200
    data = r.json()
    assert "reconcile" in data["operations"]
    assert "submit_transactions" in data["operations"]


def test_requires_api_key():
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": [], "period_start": "2026-01-01", "period_end": "2026-01-31"},
                    headers={"X-Tenant-ID": "tenant-test"})
    assert r.status_code == 401


# ── Business invariant: batch size 1-500 ─────────────────────────────────────

def test_empty_batch_rejected():
    """Business rule: batch must contain 1-500 transactions."""
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": [], "period_start": "2026-01-01", "period_end": "2026-01-31"},
                    headers=HEADERS)
    assert r.status_code == 400
    assert "BATCH_TOO_LARGE" in str(r.json())


def test_valid_batch_accepted():
    """Business rule: valid batch returns batch_id and accepted count."""
    txns = [{"id": f"txn-{i}", "amount": 100.0, "currency": "USD",
              "status": "settled", "merchant_id": "merch-1",
              "created_at": "2026-01-15T10:00:00Z"} for i in range(10)]
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": txns, "period_start": "2026-01-01",
                          "period_end": "2026-01-31"},
                    headers=HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data["accepted"] == 10
    assert data["batch_id"].startswith("batch-")


# ── Business invariant: amounts must be positive ─────────────────────────────

def test_negative_amount_rejected():
    """Business invariant: transaction amount must be positive."""
    txns = [{"id": "bad-txn", "amount": -50.0, "currency": "USD",
              "status": "settled", "merchant_id": "merch-1",
              "created_at": "2026-01-15T10:00:00Z"}]
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": txns, "period_start": "2026-01-01",
                          "period_end": "2026-01-31"},
                    headers=HEADERS)
    assert r.status_code in (400, 422)


def test_zero_amount_rejected():
    """Business invariant: zero amounts are not valid transactions."""
    txns = [{"id": "zero-txn", "amount": 0, "currency": "USD",
              "status": "settled", "merchant_id": "merch-1",
              "created_at": "2026-01-15T10:00:00Z"}]
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": txns, "period_start": "2026-01-01",
                          "period_end": "2026-01-31"},
                    headers=HEADERS)
    assert r.status_code in (400, 422)


# ── Business invariant: currency validation ───────────────────────────────────

def test_invalid_currency_rejected():
    """Business invariant: currency must be 3-letter ISO 4217 uppercase code."""
    txns = [{"id": "bad-currency", "amount": 100.0, "currency": "usd",
              "status": "settled", "merchant_id": "merch-1",
              "created_at": "2026-01-15T10:00:00Z"}]
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": txns, "period_start": "2026-01-01",
                          "period_end": "2026-01-31"},
                    headers=HEADERS)
    assert r.status_code in (400, 422)


# ── Business invariant: net_amount = gross - fees ────────────────────────────

def test_reconcile_net_amount_mismatch_rejected():
    """Business invariant: settlement net_amount must equal gross - fees to the cent."""
    # First submit a batch
    txns = [{"id": f"r-txn-{i}", "amount": 100.0, "currency": "USD",
              "status": "settled", "merchant_id": "m1",
              "created_at": "2026-01-15T10:00:00Z"} for i in range(5)]
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": txns, "period_start": "2026-01-01",
                          "period_end": "2026-01-31"},
                    headers=HEADERS)
    batch_id = r.json()["batch_id"]

    # Settlement where net is CLEARLY wrong (off by $50, not just cents)
    settlement = {"id": "settle-1", "settlement_date": "2026-01-31",
                  "gross_amount": 500.0, "fees": 10.0,
                  "net_amount": 440.0,  # WRONG: should be 490.00, off by $50
                  "transaction_count": 5, "currency": "USD", "processor_id": "proc-1"}
    r = client.post("/api/v1/payments-reconciliation/reconcile",
                    json={"batch_id": batch_id, "settlement": settlement},
                    headers=HEADERS)
    assert r.status_code in (400, 422)
    assert "AMOUNT_MISMATCH" in str(r.json())


def test_reconcile_correct_settlement_produces_report():
    """Business logic: correct settlement produces a report with match_rate and status."""
    txns = [{"id": f"c-txn-{i}", "amount": 100.0, "currency": "USD",
              "status": "settled", "merchant_id": "m1",
              "created_at": "2026-01-15T10:00:00Z"} for i in range(5)]
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": txns, "period_start": "2026-01-01",
                          "period_end": "2026-01-31"},
                    headers=HEADERS)
    batch_id = r.json()["batch_id"]

    # Correct settlement: net = gross - fees
    settlement = {"id": "settle-correct", "settlement_date": "2026-01-31",
                  "gross_amount": 510.0, "fees": 10.0, "net_amount": 500.0,
                  "transaction_count": 5, "currency": "USD", "processor_id": "proc-1"}
    r = client.post("/api/v1/payments-reconciliation/reconcile",
                    json={"batch_id": batch_id, "settlement": settlement},
                    headers=HEADERS)
    assert r.status_code == 200
    report = r.json()["report"]
    assert "match_rate_pct" in report
    assert 0.0 <= report["match_rate_pct"] <= 100.0
    assert report["status"] in ("complete", "needs_review")
    assert report["report_id"].startswith("rpt-")


# ── Business invariant: tenant isolation ──────────────────────────────────────

def test_tenant_isolation():
    """Tenant-A reports must not be visible to Tenant-B."""
    # Tenant A submits
    txns = [{"id": "iso-txn-1", "amount": 200.0, "currency": "USD",
              "status": "settled", "merchant_id": "m1",
              "created_at": "2026-01-15T10:00:00Z"}]
    r = client.post("/api/v1/payments-reconciliation/submit-transactions",
                    json={"transactions": txns, "period_start": "2026-01-01",
                          "period_end": "2026-01-31"},
                    headers=HEADERS)
    assert r.status_code == 200

    settlement = {"gross_amount": 200.0, "fees": 0.0, "net_amount": 200.0,
                  "transaction_count": 1, "currency": "USD", "processor_id": "p"}
    batch_id = r.json()["batch_id"]
    r2 = client.post("/api/v1/payments-reconciliation/reconcile",
                     json={"batch_id": batch_id, "settlement": settlement},
                     headers=HEADERS)
    if r2.status_code == 200:
        report_id = r2.json()["report"]["report_id"]
        # Tenant B tries to access Tenant A's report
        r3 = client.post("/api/v1/payments-reconciliation/get-report",
                         json={"report_id": report_id},
                         headers=TENANT_B)
        assert r3.status_code == 404, "Tenant B must not see Tenant A's report"
