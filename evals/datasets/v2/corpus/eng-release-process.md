# Release process

## Schedule
Production releases happen every second Tuesday. The code freeze starts on the Monday before at 12:00 UTC.

## Rollback
If a release causes errors, roll back with the command `deployctl rollback --to previous` and open an incident.

## Incident severity
A SEV1 incident needs a first response within 15 minutes. A SEV2 incident needs a response within 2 hours. Every SEV1 and SEV2 gets a written review within 5 business days.
