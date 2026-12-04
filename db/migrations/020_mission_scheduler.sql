-- Scheduler scan: only explicitly opted-in missions or pending cancellations.
CREATE INDEX IF NOT EXISTS missions_scheduler_scan_idx ON missions (id)
WHERE (snapshot->>'schedule_enabled'='true' AND snapshot->>'status' IN ('ready','running','review'))
   OR (snapshot->>'dag_cancel_requested'='true' AND snapshot->>'status'='cancelling');
