# #engineering on 2026-11-03

Slack messages. Times are UTC.

14:02 Emma: Payments are timing out for some customers. Error rate is about 4% since 13:50.

14:09 Finn, replying to Emma: Looking. The retry worker is hammering the bank gateway, every failure retries at once.

14:31 Finn, replying to Emma: Capped retries at 3 with a backoff of 2, 4 and 8 seconds. Error rate is back under 0.1%.

14:40 Emma, following up: Nice. I'll write it up as incident INC-2041.

16:15 Finn: Reminder that staging is rebuilt tonight, don't leave test data there.
