# Paid order job recovery

The API scans PostgreSQL every 30 seconds for orders with `status = 'paid'` and
no `pdf_path`. It submits their order IDs to the dispatcher in ascending batches
of 100. A dispatcher outage is logged and the scan retries on the next cycle.

Dispatcher submission is atomic and idempotent by order ID in Redis, so retries
from the recovery task (or concurrent API instances) do not create duplicate
jobs. This recovers missing submissions; it does not reset a job that has
already reached a terminal `failed` state.
