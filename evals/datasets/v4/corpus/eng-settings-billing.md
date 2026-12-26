# Billing service settings

## Retries

`billing_retry_max_attempts` is set to 10. Retries back off exponentially.

## Sessions

`billingSessionTimeoutSeconds` is set to 860.

## Batches

`BILLING_BATCH_SIZE` is set to 2250. Larger batches need more memory.
