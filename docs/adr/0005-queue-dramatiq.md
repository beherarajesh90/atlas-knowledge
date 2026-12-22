# ADR 0005: Dramatiq on Redis for background jobs

Status: accepted (2026-12-22)

Celery has not supported Windows since 4.0 and its default prefork pool fails there. Dramatiq reports Windows support and is simpler. Evidence for Windows is blog and forum level, so Phase 0 includes a spike (the ping actor in atlas.worker).

Decision: Dramatiq with the Redis broker. Redis runs with noeviction so queued jobs are never evicted. The Postgres job row is the source of truth and a transactional outbox feeds the queue (Phase 2). Workers run in containers; Windows matters only for running tests or a worker directly.

Spike result (2026-12-22): on native Windows the worker boots and reports ready (Dramatiq 2.2.1, 1 process, 1 thread). A job sent from the API container to the containerised worker ran end to end. A native Windows worker consuming a job from Redis was not exercised beyond boot.
