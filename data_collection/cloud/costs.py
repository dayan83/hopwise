"""Offline planning arithmetic, not a bill, performance measurement or spend cap.

Sydney public catalogues checked 2026-12-01; source links and assumptions in
docs/data_collection_aws.md. No SDK, network calls or promotional credit logic.
"""

import json


def estimate(*, interval=30, hours=24, month=1, memory=256, seconds=3,
             arm=False, waiting=False, allowances=False):
    if interval not in {30, 60} or not 1 <= hours <= 24 or month < 1 or memory not in {128, 256, 512} or seconds <= 0:
        raise ValueError("Invalid planning assumptions")
    fraction = hours / 24
    cycles = 30 * hours * 3600 / interval
    minutes = 30 * hours * 60
    dispatches = 0 if waiting else minutes
    invocations = minutes if waiting else cycles + dispatches
    rate = 0.0000133334 if arm else 0.0000166667
    # Waiting alternative: first and second HTTP cycles plus a full 30s wait.
    worker_gbs = minutes * memory / 1024 * (30 + 2 * seconds) if waiting and interval == 30 else cycles * memory / 1024 * seconds
    gbs = worker_gbs + dispatches * 0.125 * 0.3
    # 5 long-polling workers at 20s + nonempty receives/deletes + batched sends.
    # Polling count is an estimate; pollers/redeliveries can change the bill.
    sqs = 0 if waiting else minutes + cycles * 2 + 5 * (30 * hours * 3600 / 20)
    # 4 S3 writes/cycle, 1 static-provenance GET. No HEAD/LIST on success.
    # Manifests: allowance 2.5 KiB each, gzip measured 2.70 GiB/month at 30s.
    source_gib = 2.70 * 30 / interval * fraction
    manifest_gib = cycles * 2 * 2560 / 1024**3
    static_gib = 0.30  # Original national ZIP + metro ZIP + mapping/provenance.
    stored_gib = (month - 0.5) * (source_gib + manifest_gib) + static_gib
    # Conservatively 16 WRUs and 6 strongly consistent RRUs/cycle, including
    # transaction write doubling and <=3 KiB prepared receipts. Larger items
    # require more units; benchmark and audit sizes before unattended operation.
    ddb_gib = cycles * (2 * 3000 + 400) / 1024**3 * (month - 0.5)
    log_gib = cycles * 2500 / 1024**3 + dispatches * 300 / 1024**3
    costs = {
        "lambda_compute": max(0, gbs - (400000 if allowances else 0)) * rate,
        "lambda_requests": max(0, invocations - (1000000 if allowances else 0)) * 0.20 / 1e6,
        "scheduler": max(0, minutes - (14000000 if allowances else 0)) * 1.20 / 1e6,
        "sqs": max(0, sqs - (1000000 if allowances else 0)) * 0.40 / 1e6,
        "s3_put": cycles * 4 * 0.0055 / 1000,
        "s3_get": cycles * 0.00044 / 1000,
        "s3_storage": stored_gib * 0.025,
        "dynamodb_writes": cycles * 16 * 0.71 / 1e6,
        "dynamodb_reads": cycles * 6 * 0.1425 / 1e6,
        "dynamodb_storage": max(0, ddb_gib - (25 if allowances else 0)) * 0.285,
        "standard_ssm": 0,
        "kms_decrypt": max(0, cycles - (20000 if allowances else 0)) * 0.03 / 10000,
        "logs": max(0, log_gib - (5 if allowances else 0)) * 0.67
            + max(0, log_gib * 7 / 30 - (5 if allowances else 0)) * 0.033,
        # Two standard alarms, assuming the shared free allowance is available.
        "alarms": 0 if allowances else 0.20,
        "notifications_and_small_transfer_reserve": 0.05,
    }
    return {"assumptions": {"interval_seconds": interval, "hours_per_day": hours,
                "retained_month": month, "memory_mib": memory, "worker_seconds": seconds,
                "architecture": "arm64" if arm else "x86_64", "paid_waiting": waiting,
                "ongoing_allowances_available": allowances},
            "monthly_cycles": int(cycles), "sqs_requests_estimated": int(sqs),
            "stored_s3_gib_month_average": round(stored_gib, 4),
            "stored_coordination_gib_month_average": round(ddb_gib, 4),
            "items_usd": {key: round(value, 6) for key, value in costs.items()},
            "total_usd": round(sum(costs.values()), 3)}


if __name__ == "__main__":
    print(json.dumps({"gross": estimate(), "ongoing_allowances": estimate(allowances=True)}, indent=2))
